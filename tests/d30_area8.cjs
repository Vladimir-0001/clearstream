'use strict';
// Round 10 area 8, "Who's watching?" (docs/UI.md "Round 10, area 8"): this device's accounts as avatar tiles, one tap
// each, and always "Someone else…"; the household's list stays the administrator's. Day 32 (docs/UI.md "Day 32:
// remembered accounts"): the tiles are the accounts the NAS says this device stays signed in as (each its own session),
// not names kept in the browser's storage; what a tap does is tests/d32_remembered_accounts.cjs. Still true here: no
// account that never signed in on this device, no presence, no last-watched, and the server is asked nothing extra.
// The server half is tests/test_d30_area8.py (and test_d32_remembered_accounts.py).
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
  // sbx-anna is signed in; the NAS says sbx-ben is too, on this browser. sbx-cy never was.
  const b = await launch({ answers: { '/api/auth/session': { ...ANNA, accounts: [{ username: 'sbx-ben', avatar: null, asks: false }] } } });
  try {
    await b.open('#/home');
    const seen = await b.evaluate(tiles);
    assert.equal(seen.caption, '"Who\'s watching?"');
    assert.deepEqual(seen.tiles, ['sbx-ben', 'Someone else…']);
    assert.doesNotMatch(seen.html, /sbx-cy|watching now|last watched/i, 'no name that never signed in here, no presence');
    // The server was asked nothing about other accounts.
    assert.ok(!b.requests.some((r) => /accounts|users/.test(r.path)), b.requests.map((r) => r.path).join(' '));
  } finally {
    await b.close();
  }
});

test('a device only one account ever used still shows the way to switch: Someone else…', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': { ...ANNA, accounts: [] } } });
  try {
    await b.open('#/home');
    assert.deepEqual((await b.evaluate(tiles)).tiles, ['Someone else…']);
  } finally {
    await b.close();
  }
});

test('Someone else… leaves the sign-in page with the name to type, and it never reveals a name that was not signed in here', { skip }, async () => {
  let active = true;
  const b = await launch({ answers: {
    '/api/auth/session': () => (active ? ANNA : { authenticated: false, setup_required: false, accounts: [{ username: 'sbx-anna', avatar: null, asks: false }] }),
    '/api/auth/add': () => { active = false; return { authenticated: false, setup_required: false, accounts: [{ username: 'sbx-anna', avatar: null, asks: false }] }; },
  } });
  try {
    await b.open('#/home');
    await b.evaluate(() => {
      document.querySelector('#account-menu').showPopover();
      [...document.querySelectorAll('#menu-switch .menu-item')].find((x) => x.textContent === 'Someone else…').click();
    });
    await b.waitFor(() => document.activeElement?.id === 'login-user', { what: 'the name field', timeout: 8000 });
    assert.equal(await b.evaluate(() => document.querySelector('#login-user').value), '', 'no name filled in');
    assert.doesNotMatch(await b.evaluate(() => document.querySelector('#view-login')?.textContent ?? ''), /sbx-ben|sbx-cy/,
      'the sign-in page names only what this device is signed in as (day 32)');
  } finally {
    await b.close();
  }
});

// Day 32: the names this device kept in its storage before the NAS remembered accounts are not read, and are removed.
test('the old storage lists draw no tile and are cleaned at the first start', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': { ...ANNA, accounts: [] } },
    storage: { 'clearstream.accounts': JSON.stringify(['sbx-anna', null, 0, '', 'sbx-ben']), 'clearstream.avatars': '{"sbx-ben":"1:50"}' } });
  try {
    await b.open('#/home');
    assert.deepEqual((await b.evaluate(tiles)).tiles, ['Someone else…'], 'before: sbx-ben, from this browser\'s own list');
    assert.deepEqual(await b.evaluate(() => [localStorage.getItem('clearstream.accounts'), localStorage.getItem('clearstream.avatars')]), [null, null]);
  } finally {
    await b.close();
  }
});
