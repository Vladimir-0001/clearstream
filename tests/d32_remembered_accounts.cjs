'use strict';
// Day 32, the owner's P0: "account switcher need to save account cookies or else it's just a glorified sign out
// button" (docs/SECURITY.md "Day 32: remembered accounts", docs/UI.md "Day 32"). Real Chrome runs the real web app; the
// NAS is scripted as the server half behaves (tests/test_d32_remembered_accounts.py is that half, for real): a switch
// is ONE request with no password and no sign-in form; the administrator's account asks; "Someone else…" keeps this
// account signed in; "Sign out of all accounts" is offered only when there is something to sign out of.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_remembered_accounts.cjs
// SHOTS=<dir> also writes a phone-sized and a desktop screenshot of the account sheet and the sign-in page there.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PEOPLE = { 'sbx-anna': { avatar: '2:215' }, 'sbx-ben': {}, admin: { asks: true } };

// A NAS with the accounts this "device" remembers: { active, others: [names] }.
function nas(active, others, { adminPassword = 'right-pass-123' } = {}) {
  const device = { active, others: [...others], calls: [] };
  const identity = () => ({
    authenticated: !!device.active, setup_required: false, username: device.active ?? undefined, csrf_token: device.active ? 'tok-' + device.active : undefined,
    admin: device.active === 'admin', language: 'en', languages: ['en', 'fr'],
    accounts: device.others.map((n) => ({ username: n, avatar: PEOPLE[n]?.avatar ?? null, asks: !!PEOPLE[n]?.asks })),
  });
  const answers = {
    '/api/auth/session': () => identity(),
    '/api/auth/switch': (req) => {
      device.calls.push(['switch', req.body]);
      const name = req.body.username;
      if (!device.others.includes(name)) return reply(404, { detail: "This device doesn't remember that account" });
      if (PEOPLE[name]?.asks) {
        if (req.body.password == null) return reply(403, { detail: 'Enter its password', reason: 'password' });
        if (req.body.password !== adminPassword) return reply(401, { detail: 'Invalid username or password', tries_left: 4 });
      }
      device.others = [device.active, ...device.others.filter((n) => n !== name)].filter(Boolean);
      device.active = name;
      return identity();
    },
    '/api/auth/add': () => {
      device.calls.push(['add']);
      device.others = [device.active, ...device.others].filter(Boolean);
      device.active = null;
      return identity();
    },
    '/api/auth/login': (req) => {
      device.calls.push(['login', req.body.username]);
      device.others = [device.active, ...device.others.filter((n) => n !== req.body.username)].filter(Boolean);
      device.active = req.body.username;
      return identity();
    },
    '/api/auth/logout': () => {
      device.calls.push(['logout']);
      device.active = null;
      return reply(204);
    },
    '/api/auth/logout/all': () => {
      device.calls.push(['logout-all']);
      device.active = null;
      device.others = [];
      return reply(204);
    },
  };
  return { device, answers };
}

const openMenu = (b) => b.evaluate(() => document.querySelector('#account-menu').showPopover());
const menuTiles = (b) => b.evaluate(() => [...document.querySelectorAll('#menu-switch .menu-item')].map((x) => x.textContent));
const tapMenu = (b, label) => b.evaluate((l) => [...document.querySelectorAll('#menu-switch .menu-item')].find((x) => x.textContent === l).click(), label);
const shot = async (b, name) => {
  if (!process.env.SHOTS) return;
  fs.mkdirSync(process.env.SHOTS, { recursive: true });
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(process.env.SHOTS, name + '.png'), Buffer.from(data, 'base64'));
};

test('the sheet lists the accounts this device stays signed in as; no storage involved', { skip }, async () => {
  const { answers } = nas('sbx-anna', ['sbx-ben', 'admin']);
  const b = await launch({ answers, storage: { 'clearstream.accounts': JSON.stringify(['sbx-anna', 'sbx-old']), 'clearstream.avatars': '{}' } });
  try {
    await b.open('#/home');
    await openMenu(b);
    assert.deepEqual(await menuTiles(b), ['sbx-ben', 'admin', 'Someone else…'], 'the NAS\'s list, not the browser storage\'s old names');
    assert.equal(await b.evaluate(() => localStorage.getItem('clearstream.accounts') ?? localStorage.getItem('clearstream.avatars')), null,
      'the old localStorage lists leave with the first start');
    assert.equal(await b.evaluate(() => document.querySelector('#logout-all').hidden), false, 'sign out of all is offered');
    await shot(b, 'desktop-sheet');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('one tap switches: one request, no password, no sign-in form, no console error', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const b = await launch({ answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    await openMenu(b);
    await shot(b, 'phone-sheet');
    await tapMenu(b, 'sbx-ben');
    await b.waitFor(() => document.querySelector('#menu-username')?.textContent === 'sbx-ben', { what: 'the other account to be signed in' });
    assert.deepEqual(device.calls, [['switch', { username: 'sbx-ben' }]], 'before: sign out, then a password');
    assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), true, 'the sign-in form never showed');
    assert.equal(await b.evaluate(() => document.querySelector('dialog[open]')), null, 'no password dialog');
    assert.equal(await b.evaluate(() => document.querySelector('#login-pass').value), '');
    await openMenu(b);
    assert.deepEqual(await menuTiles(b), ['sbx-anna', 'Someone else…'], 'the other one is one tap back');
    assert.deepEqual(await b.errors(), [], 'no console error');
    // And back again.
    await tapMenu(b, 'sbx-anna');
    await b.waitFor(() => document.querySelector('#menu-username')?.textContent === 'sbx-anna', { what: 'the first account again' });
    assert.deepEqual(device.calls.map((c) => c[0]), ['switch', 'switch']);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('the administrator\'s tile asks for its password: wrong stays put and says so, right switches', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['admin']);
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await openMenu(b);
    await tapMenu(b, 'admin');
    await b.waitFor(() => document.querySelector('dialog[open] input[type=password]'), { what: 'the password dialog' });
    const type = (value) => b.evaluate((v) => {
      const d = document.querySelector('dialog[open]');
      d.querySelector('input').value = v;
      d.querySelector('form').requestSubmit();
    }, value);
    await type('wrong-pass-1');
    await b.waitFor(() => /Wrong password|Invalid/.test(document.querySelector('dialog[open] .form-error')?.textContent ?? ''), { what: 'the wrong-password line' });
    assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-anna', 'still anna');
    await type('right-pass-123');
    await b.waitFor(() => document.querySelector('#menu-username')?.textContent === 'admin', { what: 'the administrator' });
    assert.deepEqual(device.calls.map((c) => c[1].password ?? null), ['wrong-pass-1', 'right-pass-123']);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// Day 32 follow-up (the owner: "if a sign in isn't completed from one to the admin account it keeps the account
// switcher admin account icon raised persistently"): a tile that asks for a password was lifted ("is-picked") before
// the prompt and only put back by a re-render after a SUCCESSFUL switch, so Cancel, Esc, a tap outside, a wrong
// password or a network error left it raised. Now the lift is for the tiles that switch at once; the asking tile
// stays put while it asks, and whatever way the prompt ends, every picture sits where its neighbours' do.
const raised = (b) => b.evaluate(() => [...document.querySelectorAll('#menu-switch .av, #login-accounts .av')]
  .filter((av) => av.getBoundingClientRect().height > 0)
  .filter((av) => av.classList.contains('is-picked') || !['none', 'matrix(1, 0, 0, 1, 0, 0)'].includes(getComputedStyle(av).transform))
  .map((av) => av.closest('.menu-item')?.textContent));
const askOpen = async (b) => {
  await b.open('#/home');
  await openMenu(b);
  await tapMenu(b, 'admin');
  await b.waitFor(() => document.querySelector('dialog[open] input[type=password]'), { what: 'the password dialog' });
  assert.deepEqual(await raised(b), [], 'the asking tile is not lifted while it asks');
};
const typeInto = (b, value) => b.evaluate((v) => {
  const d = document.querySelector('dialog[open]');
  d.querySelector('input').value = v;
  d.querySelector('form').requestSubmit();
}, value);
const closed = (b) => b.waitFor(() => !document.querySelector('dialog[open]'), { what: 'the prompt closed' });
const settledAs = async (b, device, me) => {
  // The owner sees it when the switcher is opened again.
  await b.evaluate(() => { const m = document.querySelector('#account-menu'); if (!m.matches(':popover-open')) m.showPopover(); });
  assert.deepEqual(await raised(b), [], 'no tile is left raised');
  assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), me, 'still the real current account');
  assert.equal(device.active, me);
  assert.deepEqual(await menuTiles(b), ['admin', 'Someone else…'].filter((x) => x !== 'admin' || device.others.includes('admin')), 'the same tiles');
  assert.deepEqual(await b.errors(), []);
};

for (const [label, leave] of [
  ['Cancel', (b) => b.evaluate(() => [...document.querySelectorAll('dialog[open] button')].find((x) => x.textContent === 'Cancel').click())],
  ['Esc', async (b) => {
    for (const type of ['keyDown', 'keyUp']) await b.send('Input.dispatchKeyEvent', { type, key: 'Escape', code: 'Escape', windowsVirtualKeyCode: 27 });
  }],
  ['a tap outside the dialog', (b) => b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: 2, y: 2, button: 'left', clickCount: 1 })
    .then(() => b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 2, y: 2, button: 'left', clickCount: 1 }))],
]) {
  test(`leaving the administrator's password prompt with ${label} leaves no tile raised`, { skip }, async () => {
    const { device, answers } = nas('sbx-anna', ['admin']);
    const b = await launch({ answers });
    try {
      await askOpen(b);
      await leave(b);
      await closed(b);
      await settledAs(b, device, 'sbx-anna');
      assert.deepEqual(device.calls, [], 'no request was made');
    } finally {
      await b.close();
    }
  });
}

test('a wrong password, then Cancel, leaves no tile raised', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['admin']);
  const b = await launch({ answers });
  try {
    await askOpen(b);
    await typeInto(b, 'wrong-pass-1');
    await b.waitFor(() => /Wrong password|Invalid/.test(document.querySelector('dialog[open] .form-error')?.textContent ?? ''), { what: 'the wrong-password line' });
    assert.deepEqual(await raised(b), [], 'not raised while the error shows either');
    await b.evaluate(() => [...document.querySelectorAll('dialog[open] button')].find((x) => x.textContent === 'Cancel').click());
    await closed(b);
    await settledAs(b, device, 'sbx-anna');
    assert.equal(device.calls.length, 1, 'only the wrong attempt');
  } finally {
    await b.close();
  }
});

test('a network error, then Cancel, leaves no tile raised', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['admin']);
  const b = await launch({ answers });
  try {
    await askOpen(b);
    await b.evaluate(() => { window.fetch = () => Promise.reject(new TypeError('Failed to fetch')); });
    await typeInto(b, 'right-pass-123');
    await b.waitFor(() => document.querySelector('dialog[open] .form-error')?.textContent, { what: 'the error line' });
    await b.evaluate(() => [...document.querySelectorAll('dialog[open] button')].find((x) => x.textContent === 'Cancel').click());
    await closed(b);
    await settledAs(b, device, 'sbx-anna');
  } finally {
    await b.close();
  }
});

test('the sign-in page: the administrator\'s tile left without a switch is not raised either (phone)', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['admin']);
  const b = await launch({ answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    await openMenu(b);
    await tapMenu(b, 'Someone else…');
    await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
    await b.evaluate(() => [...document.querySelectorAll('#login-accounts .menu-item')].find((x) => x.textContent === 'admin').click());
    await b.waitFor(() => document.querySelector('dialog[open] input[type=password]'), { what: 'the password dialog' });
    assert.deepEqual(await raised(b), [], 'not lifted while it asks');
    await b.evaluate(() => [...document.querySelectorAll('dialog[open] button')].find((x) => x.textContent === 'Cancel').click());
    await closed(b);
    assert.deepEqual(await raised(b), []);
    assert.deepEqual(device.calls, [['add']], 'no switch was made');
    assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), false, 'still on the sign-in page');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a tile for an account signed out elsewhere says so and refreshes the tiles', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await openMenu(b);
    device.others = []; // the administrator pressed Forget on another device
    await tapMenu(b, 'sbx-ben');
    await b.waitFor(() => /signed out/.test(document.body.textContent) && document.querySelector('#logout-all').hidden, { what: 'the notice and the refreshed sheet' });
    assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-anna');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('Someone else… keeps this account signed in; the sign-in page then offers it with a tap', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const b = await launch({ answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    await openMenu(b);
    await tapMenu(b, 'Someone else…');
    await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
    assert.deepEqual(device.calls, [['add']], 'nothing was signed out');
    const chips = () => b.evaluate(() => [...document.querySelectorAll('#login-accounts .menu-item')].map((x) => x.textContent));
    assert.deepEqual(await chips(), ['sbx-anna', 'sbx-ben'], 'every remembered account, this one included');
    assert.equal(await b.evaluate(() => document.querySelector('#login-all').hidden), false);
    await shot(b, 'phone-signin');
    // Tapping one is the switch again, not a form.
    await b.evaluate(() => [...document.querySelectorAll('#login-accounts .menu-item')].find((x) => x.textContent === 'sbx-anna').click());
    await b.waitFor(() => document.querySelector('#view-login').hidden && document.querySelector('#appbar') && !document.querySelector('#appbar').hidden, { what: 'anna back, one tap' });
    assert.deepEqual(device.calls.map((c) => c[0]), ['add', 'switch']);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('Sign out ends only this account; the sign-in page offers the others; Sign out of all clears them', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
    assert.deepEqual(device.calls, [['logout']]);
    assert.deepEqual(await b.evaluate(() => [...document.querySelectorAll('#login-accounts .menu-item')].map((x) => x.textContent)), ['sbx-ben']);
    await b.evaluate(() => document.querySelector('#login-all').click());
    await b.waitFor(() => document.querySelector('#login-accounts').hidden && document.querySelector('#login-all').hidden, { what: 'no accounts left' });
    assert.deepEqual(device.calls.map((c) => c[0]), ['logout', 'logout-all']);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a device with no other account shows no Sign out of all, no chips, and the old Someone else…', { skip }, async () => {
  const { answers } = nas('sbx-anna', []);
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await openMenu(b);
    assert.deepEqual(await menuTiles(b), ['Someone else…']);
    assert.equal(await b.evaluate(() => document.querySelector('#logout-all').hidden), true);
  } finally {
    await b.close();
  }
});
