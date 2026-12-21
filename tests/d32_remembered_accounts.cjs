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
const { launch, chrome, reply, text } = require('./sheet_browser.js');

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

for (const mode of ['winner first', 'refresh first', 'password prompt']) {
  test(`a stale switch clears the old watchlist and follows the winning tab: ${mode}`, { skip }, async () => {
    const target = mode === 'password prompt' ? 'admin' : 'sbx-cy';
    const { device, answers } = nas('sbx-anna', ['sbx-ben', target]);
    const session = answers['/api/auth/session'];
    const reads = [];
    let early = mode === 'refresh first';
    answers['/api/entertainment/watchlist'] = () => {
      reads.push(device.active);
      return [{ id: 'tt1000001', kind: 'movie', title: 'Private list ' + device.active, genres: [], year: '2016' }];
    };
    answers['/api/auth/switch'] = () => {
      device.active = 'sbx-ben';
      device.others = ['sbx-anna', target];
      return reply(409, { reason: 'stale', detail: 'Another tab switched accounts.' });
    };
    answers['/api/auth/session'] = () => {
      if (device.active === 'sbx-ben' && early) {
        early = false;
        return { authenticated: false, setup_required: false, accounts: [] };
      }
      return session();
    };
    const b = await launch({ answers });
    try {
      await b.open('#/watchlist');
      await b.waitFor(() => document.querySelector('#watchlist-grid')?.innerHTML.includes('Private list sbx-anna'), { what: 'Anna’s card' });
      await openMenu(b);
      await tapMenu(b, target);
      if (mode === 'password prompt') {
        await b.waitFor(() => document.querySelector('dialog[open] input[type=password]'), { what: 'the password dialog' });
        await typeInto(b, 'right-pass-123');
      }
      await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'the winning identity' });
      assert.equal(await b.evaluate(() => document.querySelector('#view-watchlist').hidden), true, 'Anna’s list was still visible under Ben');
      assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), true);
      assert.deepEqual(await menuTiles(b), ['sbx-anna', target, 'Someone else…']);
      await b.evaluate(() => { location.hash = '#/watchlist'; });
      await b.waitFor(() => !document.querySelector('#view-watchlist').hidden && document.querySelector('#watchlist-grid').innerHTML.includes('Private list sbx-ben'), { what: 'Ben’s own card' });
      assert.deepEqual(reads, ['sbx-anna', 'sbx-ben']);
      assert.equal(await b.evaluate(() => document.querySelector('#watchlist-grid').innerHTML.includes('sbx-anna')), false);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('a switch notification supersedes a delayed session check without sharing identity data', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben', 'sbx-cy']);
  const session = answers['/api/auth/session'];
  let release;
  const waiting = new Promise((resolve) => { release = resolve; });
  let pending = false;
  answers['/api/auth/switch'] = () => {
    pending = true;
    return reply(409, { reason: 'stale', detail: 'Another tab switched accounts.' });
  };
  answers['/api/auth/session'] = async () => {
    const snapshot = session();
    if (pending) {
      pending = false;
      device.active = 'sbx-ben';
      device.others = ['sbx-anna', 'sbx-cy'];
      await waiting;
    }
    return snapshot;
  };
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await openMenu(b);
    await b.evaluate(() => {
      const request = window.fetch;
      window.fetch = async (...args) => {
        const response = await request(...args);
        if (String(args[0]).startsWith('/api/auth/session')) {
          const s = await response.clone().json();
          if (s.username === 'sbx-anna') window.oldReturned = true;
        }
        return response;
      };
    });
    await tapMenu(b, 'sbx-cy');
    await b.waitFor(() => /Another tab switched/.test(document.body.textContent), { what: 'the stale response' });
    await b.evaluate(() => {
      const channel = new BroadcastChannel('clearstream-client-id');
      channel.postMessage({ switched: true });
      channel.close();
    });
    await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'the newer check to win' });
    release();
    await b.waitFor(() => window.oldReturned, { what: 'the delayed check to return' });
    await b.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
    assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-ben');
    assert.deepEqual(await menuTiles(b), ['sbx-anna', 'sbx-cy', 'Someone else…']);
    assert.deepEqual(await b.errors(), []);
  } finally { release(); await b.close(); }
});

// Day 32 r3 (review of #641 r2; docs/SECURITY.md "Day 32 r3"). A held answer is a promise the test releases; the page's
// own frames settle the rest. Every account name the header ever showed is recorded, so a flash of a stale identity fails.
const held = () => { let release; const gate = new Promise((r) => { release = r; }); return { gate, release }; };
const signal = () => { let fire; const fired = new Promise((r) => { fire = r; }); return { fired, fire }; };
const notice = (b) => b.evaluate(() => { const c = new BroadcastChannel('clearstream-client-id'); c.postMessage({ switched: true }); c.close(); });
const settle = (b) => b.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done()))));
const watchNames = (b) => b.evaluate(() => {
  window.shownNames = [];
  const el = document.querySelector('#menu-username');
  new MutationObserver(() => window.shownNames.push(el.textContent)).observe(el, { childList: true, characterData: true, subtree: true });
});
const lists = (device) => () => device.active === 'sbx-anna'
  ? [{ id: 'tt1000001', kind: 'movie', title: 'Private list sbx-anna', genres: [], year: '2016' }] : [];

test('r3 HIGH 1: a switch success that crossed a newer switch notice is read again, never shown', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben', 'sbx-cy']);
  const session = answers['/api/auth/session'], doSwitch = answers['/api/auth/switch'];
  answers['/api/entertainment/watchlist'] = lists(device);
  const body = held(), check = held(), switched = signal(), checking = signal();
  answers['/api/auth/switch'] = async (req) => {
    const out = doSwitch(req); // committed: Cy's cookies are in the jar, and tab B may use them
    switched.fire();
    await body.gate; // the answer is held on its way back
    return out;
  };
  let hold = false;
  answers['/api/auth/session'] = async () => {
    const out = session();
    if (hold) { hold = false; checking.fire(); await check.gate; }
    return out;
  };
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await watchNames(b);
    await openMenu(b);
    await tapMenu(b, 'sbx-cy');
    await switched.fired;
    // Tab B, signed in as Cy through the shared jar, switches to Ben and tells this tab.
    device.active = 'sbx-ben';
    device.others = ['sbx-cy', 'sbx-anna'];
    hold = true;
    await notice(b);
    await checking.fired; // this tab's check for Ben is held
    body.release(); // Cy's older answer arrives first
    await b.waitFor(() => document.querySelector('#menu-username').textContent !== 'sbx-anna', { what: 'an identity after the switch' });
    check.release(); // then the held check for Ben
    await settle(b);
    await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'Ben, the jar’s account' });
    await settle(b);
    assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-ben');
    assert.equal((await b.evaluate(() => window.shownNames)).includes('sbx-cy'), false, 'Cy’s stale identity was shown');
    assert.deepEqual(await menuTiles(b), ['sbx-cy', 'sbx-anna', 'Someone else…']);
    assert.deepEqual(await b.errors(), []);
  } finally { body.release(); check.release(); await b.close(); }
});

test('r3 HIGH 2: a held launch check never installs its account over a finished switch notice', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const session = answers['/api/auth/session'];
  const reads = [];
  answers['/api/entertainment/watchlist'] = () => { reads.push(device.active); return lists(device)(); };
  const launchCheck = held(), asked = signal();
  let first = true;
  answers['/api/auth/session'] = async () => {
    const out = session();
    if (first) { first = false; asked.fire(); await launchCheck.gate; }
    return out;
  };
  const b = await launch({ answers });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/#/watchlist' });
    await asked.fired; // the launch check (Anna) is on its way and held
    await b.waitFor(() => document.readyState === 'complete', { what: 'app.js to run' });
    await watchNames(b);
    device.active = 'sbx-ben'; // another tab switches to Ben
    device.others = ['sbx-anna'];
    await notice(b);
    await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'the notice’s check to land' });
    launchCheck.release(); // Anna's launch answer arrives last
    await settle(b);
    await b.evaluate(() => { location.hash = '#/watchlist'; });
    await b.waitFor(() => !document.querySelector('#view-watchlist').hidden, { what: 'My List' });
    await settle(b);
    assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-ben');
    assert.equal((await b.evaluate(() => window.shownNames)).includes('sbx-anna'), false, 'Anna’s launch answer was shown');
    assert.equal(await b.evaluate(() => document.querySelector('#watchlist-grid').innerHTML.includes('sbx-anna')), false);
    assert.equal(reads.includes('sbx-anna'), false, 'a list was read as Anna');
    assert.deepEqual(await b.errors(), []);
  } finally { launchCheck.release(); await b.close(); }
});

for (const mode of ['late success', 'late failure', 'old Undo']) {
  test(`r3 HIGH 3: an edit made as Anna stays Anna's after a switch notice: ${mode}`, { skip }, async () => {
    const { device, answers } = nas('sbx-anna', ['sbx-ben']);
    answers['/api/entertainment/watchlist'] = lists(device);
    const edit = held(), sent = signal(), puts = [];
    answers['/api/entertainment/watchlist/movie/tt1000001'] = async (req) => {
      if (req.method !== 'DELETE') { puts.push([req.method, device.active]); return reply(204); }
      sent.fire();
      await edit.gate;
      return mode === 'late failure' ? reply(409, { detail: 'Try again' }) : reply(204);
    };
    const b = await launch({ answers });
    try {
      await b.open('#/watchlist');
      await b.waitFor(() => document.querySelectorAll('#view-watchlist .card').length === 1, { what: 'Anna’s card' });
      await b.click('#view-watchlist .card');
      await b.waitFor(() => !!document.querySelector('#title-dialog[open] button[data-watch]'), { what: 'the title sheet' });
      await b.evaluate(() => document.querySelector('#title-dialog[open] button[data-watch]').click());
      await sent.fired;
      if (mode === 'old Undo') {
        edit.release();
        await b.waitFor(() => !!document.querySelector('.toast .toast-action'), { what: 'the Undo toast' });
        await b.evaluate(() => { window.oldUndo = document.querySelector('.toast .toast-action'); });
      }
      device.active = 'sbx-ben';
      device.others = ['sbx-anna'];
      await notice(b);
      await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'Ben' });
      await b.evaluate(() => { location.hash = '#/watchlist'; });
      await b.waitFor(() => !document.querySelector('#view-watchlist').hidden, { what: 'Ben’s My List' });
      if (mode === 'old Undo') {
        assert.equal(await b.evaluate(() => !!document.querySelector('#toasts .toast:not(.is-leaving) .toast-action')), false, 'Anna’s Undo outlived the switch');
        await b.evaluate(() => window.oldUndo.click()); // a press that beat the toast's removal
      } else edit.release();
      await settle(b);
      await settle(b);
      assert.equal(await b.evaluate(() => document.querySelector('#watchlist-grid').innerHTML.includes('Private list')), false, 'Anna’s title in Ben’s list');
      assert.equal(await b.evaluate(() => [...document.querySelectorAll('#toasts .toast:not(.is-leaving)')].some((t) => /My List/.test(t.textContent))), false, 'Anna’s toast under Ben');
      assert.deepEqual(puts, [], 'a save was sent as Ben');
      assert.deepEqual(await b.errors(), []);
    } finally { edit.release(); await b.close(); }
  });
}

// Day 32 r4 (review of #641 r3; docs/SECURITY.md "Day 32 r4"): the same class, account-scoped state that outlives a
// switch, swept through the password sign-in, Auto-get and Not interested.
const signIn = (b, name) => b.evaluate((n) => {
  document.querySelector('#login-user').value = n;
  document.querySelector('#login-pass').value = 'any-pass-123';
  document.querySelector('#login-form').requestSubmit();
}, name);
for (const order of ['body after the notice', 'body before the notice’s check']) {
  test(`r4 HIGH A: a sign-in answer that crossed a switch notice is read again, never shown: ${order}`, { skip }, async () => {
    const { device, answers } = nas('sbx-anna', []);
    const session = answers['/api/auth/session'], login = answers['/api/auth/login'];
    answers['/api/entertainment/watchlist'] = () => (device.active === 'sbx-ben'
      ? [{ id: 'tt1000002', kind: 'movie', title: 'Private list sbx-ben', genres: [], year: '2016' }] : []);
    const body = held(), check = held(), committed = signal(), checking = signal();
    answers['/api/auth/login'] = async (req) => {
      const out = login(req); // Cy's cookies are in the jar
      committed.fire();
      await body.gate;
      return out;
    };
    let hold = false;
    answers['/api/auth/session'] = async () => {
      const out = session();
      if (hold) { hold = false; checking.fire(); await check.gate; }
      return out;
    };
    const b = await launch({ answers });
    try {
      await b.open('#/home');
      device.active = null; // another tab signed out; this one follows to the sign-in page
      await notice(b);
      await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
      await watchNames(b);
      await signIn(b, 'sbx-cy');
      await committed.fired;
      device.active = 'sbx-ben'; // tab B, signed in as Cy through the shared jar, switches to Ben and says so
      device.others = ['sbx-cy'];
      hold = order !== 'body after the notice';
      await notice(b);
      if (hold) {
        await checking.fired; // the notice's check for Ben is held; Cy's sign-in answer arrives first
        body.release();
        await settle(b);
        check.release();
      } else {
        await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'Ben from the notice' });
        await b.evaluate(() => { location.hash = '#/watchlist'; });
        await b.waitFor(() => document.querySelector('#watchlist-grid')?.innerHTML.includes('Private list sbx-ben'), { what: 'Ben’s list' });
        body.release(); // then Cy's older answer
      }
      await settle(b);
      await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben' && document.querySelector('#view-login').hidden, { what: 'Ben, the jar’s account', timeout: 5000 }).catch(() => {});
      await settle(b);
      assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-ben', 'the name is not the jar’s account');
      assert.equal((await b.evaluate(() => window.shownNames)).includes('sbx-cy'), false, 'Cy’s stale identity was shown');
      assert.equal(await b.evaluate(() => document.querySelector('#login-pass').value), '', 'the password stayed in the form');
      assert.deepEqual(await b.errors(), []);
    } finally { body.release(); check.release(); await b.close(); }
  });
}

const SHOW = { id: 'tt0000050', kind: 'series', title: 'Sandbox Show', year: '2020', description: 'Words.', poster: null, backdrop: null,
  genres: ['Drama'], cast: [], directors: [], runtime: '25 min', episodes: [{ season: 1, episode: 1, title: 'One', released: '2020-01-01', overview: '' }] };
const MISSING = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  summary: { seasons: 1, ready: 0, specials_ready: 0, missing: 1, downloading: 0, upcoming: 0, unknown: 0, total: 1, complete: false } };
const FOLLOW = { title_id: SHOW.id, title: SHOW.title, kind: 'series', quality: '1080', max_bytes: null, backfill: false, followed_at: 1764720000 };
for (const mode of ['old Undo', 'late stop', 'late start', 'old Get missing']) {
  test(`r4 HIGH B: Auto-get as Anna stays Anna's after a switch notice: ${mode}`, { skip }, async () => {
    const { device, answers } = nas('sbx-anna', ['sbx-ben']);
    const starting = mode === 'late start' || mode === 'old Get missing';
    const writes = [], late = held(), sent = signal();
    Object.assign(answers, {
      [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: MISSING,
      '/api/follows': () => (device.active === 'sbx-anna' && !starting ? [FOLLOW] : []),
      [`/api/follows/${SHOW.id}/missing`]: (req) => { writes.push([req.method, 'missing', device.active]); return FOLLOW; },
      [`/api/follows/${SHOW.id}`]: async (req) => {
        if (req.method === 'GET') return device.active === 'sbx-anna' && !starting ? { following: true, follow: FOLLOW } : { following: false };
        writes.push([req.method, device.active]);
        if (device.active !== 'sbx-anna') return req.method === 'DELETE' ? reply(204) : FOLLOW;
        sent.fire();
        if (mode.startsWith('late')) await late.gate;
        return req.method === 'DELETE' ? reply(204) : FOLLOW;
      },
    });
    const b = await launch({ answers });
    try {
      await b.open('#/home');
      await b.evaluate(() => localStorage.setItem('clearstream.rights.sbx-anna', '1')); // the statement, acknowledged as Anna
      await b.evaluate((id) => { location.hash = `#/title/series/${id}`; }, SHOW.id);
      const label = starting ? 'Auto-get new episodes' : 'Auto-get: on';
      await b.waitFor((l) => document.querySelector('#title-dialog[open] .btn-follow')?.ariaLabel === l, { what: label }, label);
      await b.click('#title-dialog .btn-follow');
      if (!starting) {
        await b.waitFor(() => !!document.querySelector('dialog[open] .follow-sheet .follow-stop'), { what: 'the follow sheet' });
        await b.click('dialog[open] .follow-sheet .follow-stop');
      }
      await sent.fired;
      if (!mode.startsWith('late')) {
        await b.waitFor(() => !!document.querySelector('#toasts .toast .toast-action'), { what: 'the toast’s action' });
        await b.evaluate(() => { window.oldAction = document.querySelector('#toasts .toast .toast-action'); });
      }
      writes.length = 0;
      device.active = 'sbx-ben';
      device.others = ['sbx-anna'];
      await notice(b);
      await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'Ben' });
      if (mode.startsWith('late')) late.release();
      else {
        assert.equal(await b.evaluate(() => !!document.querySelector('#toasts .toast:not(.is-leaving) .toast-action')), false, 'Anna’s toast action outlived the switch');
        await b.evaluate(() => window.oldAction.click()); // a press that beat the toast's removal
      }
      await settle(b);
      await settle(b);
      assert.equal(await b.evaluate(() => [...document.querySelectorAll('#toasts .toast:not(.is-leaving)')].some((t) => /Auto-get|missing/.test(t.textContent))), false, 'Anna’s Auto-get toast under Ben');
      assert.deepEqual(writes.filter(([, who]) => who === 'sbx-ben' || who === 'missing'), [], 'an Auto-get write was sent as Ben');
      await b.evaluate((id) => { location.hash = `#/title/series/${id}`; }, SHOW.id); // Ben opens the show
      await b.waitFor(() => !!document.querySelector('#title-dialog[open] .btn-follow'), { what: 'Ben’s Auto-get button' });
      await settle(b);
      assert.equal(await b.evaluate(() => document.querySelector('#title-dialog[open] .btn-follow').ariaLabel), 'Auto-get new episodes', 'Anna’s follow in Ben’s state');
      assert.deepEqual(await b.errors(), []);
    } finally { late.release(); await b.close(); }
  });
}

test('r4 LOW C: Not interested as Anna leaves no "Hidden" toast or Undo under Ben', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const pick = { id: 'tt0400007', kind: 'movie', title: 'Anna’s pick', year: '2001', genres: ['Drama'], poster: null, backdrop: null };
  const writes = [];
  Object.assign(answers, {
    '/api/entertainment/recommendations': () => ({ hero: null, for_you: device.active === 'sbx-anna' ? [pick] : [], explore: [], personalized: true, stale: false }),
    [`/api/entertainment/recommendations/dismiss/movie/${pick.id}`]: (req) => { writes.push([req.method, device.active]); return reply(204); },
  });
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.card-remove[aria-label="Not interested in Anna’s pick"]'), { what: 'Anna’s pick' });
    await b.evaluate(() => document.querySelector('.card-remove[aria-label="Not interested in Anna’s pick"]').click());
    await b.waitFor(() => [...document.querySelectorAll('#toasts .toast')].some((t) => /Hidden/.test(t.textContent)), { what: 'the Hidden toast' });
    device.active = 'sbx-ben';
    device.others = ['sbx-anna'];
    await notice(b);
    await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'Ben' });
    await settle(b);
    assert.equal(await b.evaluate(() => [...document.querySelectorAll('#toasts .toast:not(.is-leaving)')].some((t) => /Hidden|Anna’s pick/.test(t.textContent))), false, 'Anna’s title under Ben');
    assert.deepEqual(writes, [['PUT', 'sbx-anna']]);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// Day 32 r5 (review of #641 r4; docs/SECURITY.md "Day 32 r5"). MED D: every answer that moved this browser's cookies tells
// the other tabs, as a bare invalidation; a sign-in and "Someone else…" did not, so tab B kept showing the old account.
const hear = (b) => b.evaluate(() => {
  window.heard = [];
  new BroadcastChannel('clearstream-client-id').onmessage = (m) => window.heard.push(m.data);
});
for (const way of ['a password sign-in', 'Someone else…']) {
  test(`r5 MED D: ${way} tells the other tabs, and says nothing about who`, { skip }, async () => {
    const { device, answers } = nas('sbx-anna', ['sbx-ben']);
    const b = await launch({ answers });
    try {
      await b.open('#/home');
      if (way === 'Someone else…') {
        await hear(b);
        await openMenu(b);
        await tapMenu(b, 'Someone else…');
        await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
      } else {
        device.active = null; // another tab signed out; this one follows to the sign-in page
        await notice(b);
        await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
        await hear(b);
        await signIn(b, 'sbx-cy');
        await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-cy', { what: 'Cy' });
      }
      await b.waitFor(() => window.heard.length > 0, { what: 'a notice to the other tabs', timeout: 3000 }).catch(() => {});
      assert.deepEqual(await b.evaluate(() => window.heard), [{ switched: true }], 'the other tabs were not told, or were told more');
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

// Day 32 r6 (review of #648 r5; docs/SECURITY.md "Day 32 r6"). MED 3: a sign-out moves the cookies too: Sign out, Sign out of
// all (the sheet's, and the sign-in page's, which keeps the form open) each tell the other tabs once, with no name; a sign-out
// the NAS refused tells nobody.
for (const [way, button, active, fails] of [
  ['Sign out', '#logout-btn', 'sbx-anna', false],
  ['Sign out of all (the sheet)', '#logout-all', 'sbx-anna', false],
  ['Sign out of all (the sign-in page)', '#login-all', 'form', false],
  ['a Sign out the NAS refused', '#logout-btn', 'sbx-anna', true],
]) {
  test(`r6 MED 3: ${way} ${fails ? 'tells nobody' : 'tells the other tabs, and says nothing about who'}`, { skip }, async () => {
    const { device, answers } = nas('sbx-anna', ['sbx-ben']);
    let asked = false;
    if (fails) answers['/api/auth/logout'] = () => { asked = true; return reply(503, { detail: 'Try again' }); };
    const b = await launch({ answers });
    try {
      await b.open('#/home');
      if (active === 'form') { // signed out of Anna first: the sign-in page, Ben's tile and Sign out of all on it
        await b.evaluate(() => document.querySelector('#logout-btn').click());
        await b.waitFor(() => !document.querySelector('#login-all').hidden, { what: 'the sign-in page, Sign out of all on it' });
      }
      await hear(b);
      await b.evaluate((sel) => document.querySelector(sel).click(), button);
      if (fails) {
        await b.waitFor(() => window.heard.length > 0, { what: 'a notice', timeout: 3000 }).catch(() => {});
        assert.equal(asked, true, 'the sign-out never went out');
        assert.deepEqual(await b.evaluate(() => window.heard), [], 'a refused sign-out told the other tabs');
      } else {
        await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
        await b.waitFor(() => window.heard.length > 0, { what: 'a notice to the other tabs', timeout: 3000 }).catch(() => {});
        assert.deepEqual(await b.evaluate(() => window.heard), [{ switched: true }], 'the other tabs were not told, or were told more');
        assert.equal(device.active, null);
        if (active === 'form') assert.deepEqual(device.others, [], 'the remembered accounts stayed');
      }
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

// r6 MED 1: on the sign-in page, a notice's session check out (Anna still in when the NAS read it), Sign out of all
// answers first: the check's late answer must not open the app as Anna.
test('r6 MED 1: a session check read before Sign out of all, answered after it, leaves the sign-in page', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const session = answers['/api/auth/session'];
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await b.waitFor(() => !document.querySelector('#login-all').hidden, { what: 'the sign-in page, Sign out of all on it' });
    const answer = held(), read = signal();
    answers['/api/auth/session'] = async () => {
      device.active = 'sbx-anna'; // another tab put Anna back; this read sees her
      const out = session();
      read.fire();
      await answer.gate;
      return out;
    };
    await notice(b);
    await read.fired;
    answers['/api/auth/session'] = session;
    await b.evaluate(() => document.querySelector('#login-all').click());
    await b.waitFor(() => document.querySelector('#login-accounts').hidden, { what: 'Sign out of all answered' });
    answer.release();
    await b.waitFor(() => !document.querySelector('#view-login').hidden && !document.querySelector('#appbar')?.offsetParent, { what: 'the sign-in page' }).catch(() => {});
    await settle(b);
    await b.waitFor(() => false, { what: 'a late open', timeout: 1500 }).catch(() => {});
    assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), false, 'the old check opened the app as Anna');
    assert.equal(await b.evaluate(() => document.querySelector('#login-accounts').hidden), true, 'a tile came back');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// r6 MED 2: a password sign-in, and Ben's tile tapped while it is out: both answer 200; Ben is in, with no session
// re-read (the NAS's 503s there kept the form signed out).
test('r6 MED 2: a password sign-in, then a remembered tile tapped while it is out: the tile\'s account is in', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const login = answers['/api/auth/login'], session = answers['/api/auth/session'];
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await b.waitFor(() => !document.querySelector('#login-accounts').hidden, { what: 'the sign-in page, Ben\'s tile on it' });
    const answer = held(), sent = signal();
    answers['/api/auth/login'] = async (req) => { sent.fire(); await answer.gate; return login(req); };
    let reads = 0;
    answers['/api/auth/session'] = () => { reads++; return reply(503, { detail: 'Busy' }); };
    await signIn(b, 'sbx-cy');
    await sent.fired;
    await b.evaluate(() => [...document.querySelectorAll('#login-accounts .menu-item')].find((x) => x.textContent === 'sbx-ben').click());
    // the tile's picture grows first (320 ms), then the switch joins authApi's line behind the sign-in
    await b.waitFor(() => false, { what: 'the switch queued', timeout: 1500 }).catch(() => {});
    answer.release();
    await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben' && document.querySelector('#view-login').hidden, { what: 'Ben in' });
    await settle(b);
    assert.equal(reads, 0, 'the sign-in voided the switch: the page re-read its session');
    assert.deepEqual(device.calls.map((c) => c[0]), ['logout', 'login', 'switch']);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// Day 32 r7 (review of #648 r6; docs/SECURITY.md "Day 32 r7"): one local-op counter decides which answer may act, and
// the server's confirmed word about who is signed in beats the screen. tests/d41_web_session_r10.cjs walks every
// interleaving in a vm; these run the three reviewed orderings in real Chrome.
const loginTile = (b, name) => b.evaluate((n) => [...document.querySelectorAll('#login-accounts .menu-item')].find((x) => x.textContent === n).click(), name);
const toForm = async (b) => {
  await b.open('#/home');
  await b.evaluate(() => document.querySelector('#logout-btn').click());
  await b.waitFor(() => !document.querySelector('#login-accounts').hidden, { what: 'the sign-in page, the remembered tiles on it' });
};
const inAs = (b, name, what) => b.waitFor((n) => document.querySelector('#menu-username').textContent === n && document.querySelector('#view-login').hidden,
  { what }, name);

// r7 MED 1: Cy's password sign-in is out; the administrator's tile asks, its switch answers 503, then Cancel: Cy's
// sign-in succeeded, so Cy is in (r6 kept the form up and never entered the app).
test('r7 MED 1: a sign-in held, a prompted switch that fails, then Cancel: the sign-in\'s account is in', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['admin']);
  const login = answers['/api/auth/login'];
  const b = await launch({ answers });
  try {
    await toForm(b);
    const answer = held(), sent = signal(), tried = signal();
    answers['/api/auth/login'] = async (req) => { sent.fire(); await answer.gate; return login(req); };
    answers['/api/auth/switch'] = (req) => { device.calls.push(['switch', req.body]); tried.fire(); return reply(503, { detail: 'Busy' }); };
    await signIn(b, 'sbx-cy');
    await sent.fired;
    await loginTile(b, 'admin');
    await b.waitFor(() => document.querySelector('dialog[open] input[type=password]'), { what: 'the password dialog' });
    await typeInto(b, 'right-pass-123'); // the switch joins authApi's line behind the sign-in
    answer.release();
    await tried.fired;
    await settle(b);
    await b.evaluate(() => [...document.querySelectorAll('dialog[open] button')].find((x) => x.textContent === 'Cancel')?.click());
    await closed(b);
    await inAs(b, 'sbx-cy', 'Cy in');
    assert.equal(device.active, 'sbx-cy');
    assert.equal(await b.evaluate(() => document.querySelector('#login-pass').value), '', 'the password stayed in the form');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// r7 MED 2: a sign-in out, Ben's tile tapped (its one-tap switch queued behind it), then another tab's notice; every
// session read answers 503. Both moves answer 200: Ben is in (r6: 6 reads, the form up, nobody).
test('r7 MED 2: a sign-in, a queued one-tap switch and a tab notice, reads 503: the switch\'s account is in', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const login = answers['/api/auth/login'];
  const b = await launch({ answers });
  try {
    await toForm(b);
    const answer = held(), sent = signal();
    answers['/api/auth/login'] = async (req) => { sent.fire(); await answer.gate; return login(req); };
    let reads = 0;
    answers['/api/auth/session'] = () => { reads++; return reply(503, { detail: 'Busy' }); };
    await signIn(b, 'sbx-cy');
    await sent.fired;
    await loginTile(b, 'sbx-ben');
    await b.waitFor(() => false, { what: 'the switch queued', timeout: 1500 }).catch(() => {}); // the picture grows first
    await notice(b);
    answer.release();
    await inAs(b, 'sbx-ben', 'Ben in');
    await b.waitFor(() => false, { what: 'a late change', timeout: 2500 }).catch(() => {}); // the notice's retries end
    await settle(b);
    assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-ben', 'a 503 read took Ben off the screen');
    assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), true, 'the form came back');
    assert.deepEqual(device.calls.map((c) => c[0]), ['logout', 'login', 'switch']);
    assert.ok(reads <= 4, `the notice's check read ${reads} times`);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// r7 MED 3: another tab signed Anna out (Ben's tile stays). The first read that says so hides Anna at once; the reads
// after it hang until the one 45 s limit aborts them (r6 kept Anna up through ~136 s of retries).
test('r7 MED 3: a signed-out answer hides the account at once; the hung retries end at the one 45 s limit', { skip, timeout: 90000 }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const session = answers['/api/auth/session'];
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await b.evaluate(() => {
      window.aborted = 0;
      const f = window.fetch;
      window.fetch = (...a) => f(...a).catch((e) => { if (String(a[0]).includes('reconcile=1')) window.aborted++; throw e; });
    });
    let reads = 0;
    const never = held();
    answers['/api/auth/session'] = async () => {
      if (++reads === 1) return session(); // Anna is out: signed out, Ben's tile remembered
      await never.gate; // the rest hang
      return session();
    };
    device.active = null;
    device.others = ['sbx-anna', 'sbx-ben'];
    const t0 = Date.now();
    await notice(b); // Anna must go on the first answer, not after the retries
    await b.waitFor(() => !document.querySelector('#view-login').hidden && !document.querySelector('#login-accounts').hidden, { what: 'the sign-in page within 3 s', timeout: 3000 });
    await b.waitFor(() => false, { what: 'a retry out', timeout: 1500 }).catch(() => {});
    assert.equal(reads, 2, 'the retry is out and hung');
    assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), false, 'a hung retry put Anna back');
    await b.waitFor(() => window.aborted > 0, { what: 'the hung retry aborted', timeout: 50000 });
    assert.ok(Date.now() - t0 < 50000, 'the retries outlived the one 45 s limit');
    await b.waitFor(() => false, { what: 'a late change', timeout: 2000 }).catch(() => {});
    assert.ok(reads <= 4, `${reads} reads`);
    assert.equal(await b.evaluate(() => document.querySelector('#view-login').hidden), false, 'the form closed');
    assert.equal(await b.evaluate(() => document.querySelector('#appbar')?.offsetParent ? document.querySelector('#menu-username').textContent : ''), '', 'Anna is on screen');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// Day 32 r8 (review of #648 r7): an answer that isn't a confirmed identity (a 429, an unreadable 200, a 401 from a
// page request during a check) is an unknown, never "signed out": the session's word settles the page.
// On a miss, say what the page shows instead (the reason a row fails on the base).
const shows = (b) => b.evaluate(() => ({ user: document.querySelector('#menu-username').textContent,
  form: !document.querySelector('#view-login').hidden, note: (document.querySelector('#login-error')?.textContent || '').trim() }));
const inAsOr = (b, name, what) => inAs(b, name, what).catch(async (e) => { throw new Error(`${e.message}; page shows ${JSON.stringify(await shows(b))}`); });
const within = (p, what) => Promise.race([p, new Promise((_, no) => setTimeout(() => no(new Error(`never: ${what}`)), 10000))]);
// r8 MED 2: the form is up; another tab signs Ben in and its notice's check is out; Cy's sign-in voids that check and
// answers 429 (Retry-After). r7 returned before opLost, so the form stayed up while the NAS had Ben.
test('r8 MED 2: a notice\'s check voided by a sign-in that answers 429: Ben is in', { skip, timeout: 60000 }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-dee']);
  const session = answers['/api/auth/session'];
  const b = await launch({ answers });
  try {
    await toForm(b);
    const read = held(), asked = signal(), sent = signal();
    let reads = 0;
    answers['/api/auth/session'] = async () => { if (++reads === 1) { asked.fire(); await read.gate; } return session(); };
    answers['/api/auth/login'] = () => { sent.fire(); return reply(429, { detail: 'Too many tries' }, [{ name: 'Retry-After', value: '30' }]); };
    device.active = 'sbx-ben'; // another tab signed Ben in on this device
    device.others = ['sbx-anna', 'sbx-dee'];
    await notice(b);
    await within(asked.fired, "the notice's check read");
    await signIn(b, 'sbx-cy');
    await within(sent.fired, 'the sign-in sent');
    await settle(b);
    read.release(); // the voided check's read answers late: its ticket is old, so it settles nothing
    await inAsOr(b, 'sbx-ben', 'Ben in after the 429');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// r8 MED 3: Cy's sign-in succeeds but its 200 body doesn't parse (a proxy's page). r7 read the null as signed out and
// kept the form up while the NAS had Cy; now it is "Can't reach", and the session's word puts Cy in.
test('r8 MED 3: a sign-in whose 200 body is unreadable: the session is read, Cy is in', { skip, timeout: 60000 }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-dee']);
  const login = answers['/api/auth/login'];
  const b = await launch({ answers });
  try {
    await toForm(b);
    answers['/api/auth/login'] = (req) => { login(req); return text('<html>a proxy page</html>', 'text/html'); };
    await signIn(b, 'sbx-cy');
    await inAsOr(b, 'sbx-cy', 'Cy in after the unreadable 200');
    assert.equal(device.active, 'sbx-cy');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// r8 MED 1: Anna is in; her library request is out; another tab switches to Ben and its notice's check reads; then the
// library answers 401 (Anna's cookie is gone). r7's 401 showed the form and voided the read, which never settled.
test('r8 MED 1: a page request\'s 401 while a notice\'s check reads: the check settles on Ben', { skip, timeout: 60000 }, async () => {
  const { device, answers } = nas('sbx-anna', []);
  const session = answers['/api/auth/session'];
  const list = held(), listed = signal(), read = held(), asked = signal();
  answers['/api/library'] = async () => { listed.fire(); await list.gate; return reply(401, { detail: 'Not signed in' }); };
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await inAs(b, 'sbx-anna', 'Anna in');
    await b.evaluate(() => { location.hash = '#/library'; });
    await within(listed.fired, 'the library request sent as Anna');
    let reads = 0;
    answers['/api/auth/session'] = async () => { if (++reads === 1) { asked.fire(); await read.gate; } return session(); };
    device.active = 'sbx-ben'; // another tab switched to Ben
    device.others = ['sbx-anna'];
    await notice(b);
    await within(asked.fired, "the notice's check read");
    list.release(); // the 401 lands while the check's read is out
    await b.waitFor(() => false, { what: 'the 401 handled', timeout: 500 }).catch(() => {});
    read.release();
    await inAsOr(b, 'sbx-ben', 'Ben in after the check');
    assert.ok(reads <= 4, `${reads} reads`);
    assert.deepEqual(await b.errors(), []);
  } finally { list.release(); read.release(); await b.close(); }
});

// MED E: the language answer is the whole session of the cookie that sent it. Sent as Anna, held across a switch to Ben,
// it must not put Anna back in the header (or her language on Ben).
test('r5 MED E: a language change sent as Anna, answered after a switch to Ben, leaves Ben', { skip }, async () => {
  const { device, answers } = nas('sbx-anna', ['sbx-ben']);
  const session = answers['/api/auth/session'];
  const answer = held(), sent = signal();
  answers['/api/auth/language'] = async (req) => {
    const out = { ...session(), language: req.body.language }; // Anna's cookie, Anna's session
    sent.fire();
    await answer.gate;
    return out;
  };
  const b = await launch({ answers });
  try {
    await b.open('#/settings');
    await b.waitFor(() => !!document.querySelector('#account-language'), { what: 'the language card' });
    await b.evaluate(() => { const s = document.querySelector('#account-language'); s.value = 'fr'; s.dispatchEvent(new Event('change')); });
    await sent.fired;
    device.active = 'sbx-ben';
    device.others = ['sbx-anna'];
    await notice(b);
    await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'Ben' });
    await watchNames(b);
    answer.release(); // Anna's answer arrives last
    await settle(b);
    await settle(b);
    assert.equal(await b.evaluate(() => document.querySelector('#menu-username').textContent), 'sbx-ben');
    assert.deepEqual(await b.evaluate(() => window.shownNames), [], 'Anna’s identity came back');
    assert.deepEqual(await b.errors(), []);
  } finally { answer.release(); await b.close(); }
});

// LOW F: a late answer's toast belongs to the account that asked. The administrator's ratings change, answered after a
// switch to a member, must not tell the member about another account's level.
for (const outcome of ['saved', 'refused']) {
  test(`r5 LOW F: a ratings change as the administrator, ${outcome} after a switch, says nothing to the member`, { skip }, async () => {
    const { device, answers } = nas('admin', ['sbx-ben']);
    const answer = held(), sent = signal();
    Object.assign(answers, {
      '/api/admin/accounts': { accounts: [{ username: 'sbx-ben', role: 'member', ratings: 'all' }], errors: [], unattributed_downloads: 0 },
      '/api/admin/accounts/sbx-ben': async () => {
        sent.fire();
        await answer.gate;
        return outcome === 'saved' ? reply(204) : reply(409, { detail: 'Try again later' });
      },
    });
    const b = await launch({ answers });
    try {
      await b.open('#/settings');
      await b.waitFor(() => !!document.querySelector('#ratings-sbx-ben'), { what: 'the ratings row' });
      await b.evaluate(() => { const s = document.querySelector('#ratings-sbx-ben'); s.value = 'kids'; s.dispatchEvent(new Event('change')); });
      await sent.fired;
      device.active = 'sbx-ben';
      device.others = ['admin'];
      await notice(b);
      await b.waitFor(() => document.querySelector('#menu-username').textContent === 'sbx-ben', { what: 'Ben' });
      answer.release();
      await settle(b);
      await settle(b);
      assert.equal(await b.evaluate(() => [...document.querySelectorAll('#toasts .toast:not(.is-leaving)')].some((t) => /now sees|Try again/.test(t.textContent))), false, 'the administrator’s toast under Ben');
      assert.deepEqual(await b.errors(), []);
    } finally { answer.release(); await b.close(); }
  });
}

// Day 32 r9 MED 1 (review of #648 r8): sign-out comes under the same rule as every other op. On a shared device Anna's
// session has expired; she taps Sign out and the NAS answers 401 (logout sits behind CsrfDep). That 401 is a done
// sign-out: the form shows and her resume points, audio picks and name are gone. r8 only toasted and kept her shown.
const ANNA_KEYS = ['clearstream:resume:sbx-anna:m1', 'clearstream.player.audio:sbx-anna:m1'];
const annaKeys = (b) => b.evaluate((ks) => ks.filter((k) => localStorage.getItem(k) != null), ANNA_KEYS);
const seedAnna = (b) => b.evaluate((ks) => { for (const k of ks) localStorage.setItem(k, '1'); document.querySelector('#login-user').value = 'sbx-anna'; }, ANNA_KEYS);
test('r9 MED 1: a sign-out answered 401 (session expired) is done: the form, and Anna\'s resume and audio picks are gone', { skip, timeout: 60000 }, async () => {
  const { device, answers } = nas('sbx-anna', []);
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await inAs(b, 'sbx-anna', 'Anna in');
    await seedAnna(b);
    device.active = null; // her session expired on the NAS
    answers['/api/auth/logout'] = () => { device.calls.push(['logout']); return reply(401, { detail: 'Authentication required' }); };
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' })
      .catch(async (e) => { throw new Error(`${e.message}; page shows ${JSON.stringify(await shows(b))}`); });
    assert.deepEqual(await annaKeys(b), [], "Anna's resume and audio picks are gone");
    assert.equal(await b.evaluate(() => document.querySelector('#login-user').value), '');
    assert.deepEqual(device.calls, [['logout']]);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// r9 MED 1, the lost answer: the NAS ends Anna's session but its answer can't be read (a proxy's page). The sign-out asks
// the session; it says nobody, so the sign-out happened: the form, and her wipes run.
test('r9 MED 1: a sign-out whose answer is unreadable asks the session; signed out: the form, Anna\'s data gone', { skip, timeout: 60000 }, async () => {
  const { device, answers } = nas('sbx-anna', []);
  const logout = answers['/api/auth/logout'];
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await inAs(b, 'sbx-anna', 'Anna in');
    await seedAnna(b);
    answers['/api/auth/logout'] = (req) => { logout(req); return text('<html>a proxy page</html>', 'text/html'); };
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await b.waitFor(() => !document.querySelector('#view-login').hidden, { what: 'the sign-in page' })
      .catch(async (e) => { throw new Error(`${e.message}; page shows ${JSON.stringify(await shows(b))}`); });
    assert.deepEqual(await annaKeys(b), [], "Anna's resume and audio picks are gone");
    assert.equal(device.active, null);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// Day 32 r10 LOW 4 (review of #648 r9): an owed sign-out outlives the page. Anna's sign-out ends her session but its
// answer can't be read, and the check it starts never answers; she reloads. The reloaded page reads nobody: her
// resume points and audio picks go then (r9 kept the owe in memory only, so the reload forgot it).
test('r10 LOW 4: a sign-out owed when the page reloads: the reloaded page reads nobody and Anna\'s data goes', { skip, timeout: 60000 }, async () => {
  const { device, answers } = nas('sbx-anna', []);
  const logout = answers['/api/auth/logout'], session = answers['/api/auth/session'];
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await inAs(b, 'sbx-anna', 'Anna in');
    await seedAnna(b);
    answers['/api/auth/logout'] = (req) => { logout(req); return text('<html>a proxy page</html>', 'text/html'); };
    let asked = 0;
    answers['/api/auth/session'] = () => { asked++; return new Promise(() => {}); }; // the check's read never answers
    await b.evaluate(() => { window.beforeReload = 1; document.querySelector('#logout-btn').click(); });
    for (let i = 0; i < 50 && !asked; i++) await new Promise((r) => setTimeout(r, 1000));
    assert.ok(asked, 'the lost sign-out asked the session');
    assert.equal(device.active, null);
    answers['/api/auth/session'] = session;
    await b.evaluate(() => location.reload());
    await b.waitFor(() => !window.beforeReload && document.querySelector('#view-login')?.hidden === false, { what: 'the reloaded sign-in page' })
      .catch(async (e) => { throw new Error(`${e.message}; page shows ${JSON.stringify(await shows(b))}`); });
    assert.deepEqual(await annaKeys(b), [], "Anna's resume and audio picks outlived her sign-out");
    assert.equal(await b.evaluate(() => document.querySelector('#login-user').value), '');
    assert.equal(await b.evaluate(() => localStorage.getItem('clearstream.signout.owed')), null, 'the owe stayed after it ran');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
