'use strict';
// Round 10 area 8, "Who's watching?" (docs/UI.md "Round 10, area 8"). The audit: no way to switch person except Sign
// out. The lead's decision: this device's accounts as avatar tiles, one tap each, and always "Someone else…"; the
// household's list stays the administrator's (docs/SECURITY.md "Day 28: Switch account"); nothing new from the server,
// no presence or last-watched. The server half is tests/test_d30_area8.py.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_area8.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ANNA = { authenticated: true, setup_required: false, username: 'sbx-anna', csrf_token: 'x', admin: false };
const tiles = () => {
  const box = document.querySelector('#menu-switch');
  return { caption: getComputedStyle(box, '::before').content, tiles: [...box.querySelectorAll('.menu-item')].map((b) => b.textContent),
    html: box.outerHTML };
};

test('"Who\'s watching?": this device\'s other account and Someone else, no other name anywhere in it', { skip }, async () => {
  // One browser's storage: sbx-anna is signed in; sbx-ben signed in here before. sbx-cy never did.
  const b = await launch({ answers: { '/api/auth/session': ANNA }, storage: { 'clearstream.accounts': JSON.stringify(['sbx-anna', 'sbx-ben']) } });
  try {
    await b.open('#/home');
    const seen = await b.evaluate(tiles);
    assert.equal(seen.caption, '"Who\'s watching?"');
    assert.deepEqual(seen.tiles, ['sbx-ben', 'Someone else…'], 'before: sbx-ben only, and nothing on a one-account device');
    assert.doesNotMatch(seen.html, /sbx-cy|watching now|last watched/i, 'no name that never signed in here, no presence');
    // The server was asked nothing about other accounts.
    assert.ok(!b.requests.some((r) => /accounts|users/.test(r.path)), b.requests.map((r) => r.path).join(' '));
  } finally {
    await b.close();
  }
});

test('a device only one account ever used still shows the way to switch: Someone else…', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ANNA }, storage: { 'clearstream.accounts': JSON.stringify(['sbx-anna']) } });
  try {
    await b.open('#/home');
    assert.deepEqual((await b.evaluate(tiles)).tiles, ['Someone else…'], 'before: an empty list, Sign out the only door');
  } finally {
    await b.close();
  }
});

test('Someone else… signs out and leaves the name to type: it never reveals a name', { skip }, async () => {
  let signedIn = true;
  const b = await launch({ answers: {
    '/api/auth/session': () => (signedIn ? ANNA : { authenticated: false, setup_required: false }),
    '/api/auth/logout': () => { signedIn = false; return { ok: true }; },
  }, storage: { 'clearstream.accounts': JSON.stringify(['sbx-anna', 'sbx-ben']) } });
  try {
    await b.open('#/home');
    await b.evaluate(() => {
      document.querySelector('#account-menu').showPopover();
      [...document.querySelectorAll('#menu-switch .menu-item')].find((x) => x.textContent === 'Someone else…').click();
    });
    await b.waitFor(() => document.activeElement?.id === 'login-user', { what: 'the name field', timeout: 8000 });
    assert.equal(await b.evaluate(() => document.querySelector('#login-user').value), '', 'no name filled in');
    assert.doesNotMatch(await b.evaluate(() => document.querySelector('#view-login')?.textContent ?? ''), /sbx-anna|sbx-ben/,
      'the sign-in page shows no list (day 26)');
  } finally {
    await b.close();
  }
});

// The desk's review of #361 (NIT 2): corrupt storage is no name and no second "Someone else…", and isn't saved back.
test('corrupt device storage (null, 0, "") draws no extra tile and is cleaned', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ANNA }, storage: { 'clearstream.accounts': JSON.stringify(['sbx-anna', null, 0, '', 'sbx-ben']) } });
  try {
    await b.open('#/home');
    assert.deepEqual((await b.evaluate(tiles)).tiles, ['sbx-ben', 'Someone else…'], 'before: a second "Someone else…" for the null and the ""');
    assert.deepEqual(await b.evaluate(() => JSON.parse(localStorage['clearstream.accounts'])), ['sbx-anna', 'sbx-ben']);
  } finally {
    await b.close();
  }
});
