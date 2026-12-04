'use strict';
// Settings → Devices → Connect your phone (docs/IPHONE-APP.md): the button imports phone.js on its press (a start and
// Settings itself never ask for it), sends the page's own origin, and draws the server's QR modules with the server's
// words. Inside the iPhone app's web view there is no button. In headless Chrome with the server answered.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_phone_qr.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, ORIGIN } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
// A 21-module code is enough to check the drawing: the first row dark, the second light past the finder.
const modules = Array.from({ length: 21 }, (_, y) => (y === 0 ? '1'.repeat(21) : '1' + '0'.repeat(20)));
const answers = {
  '/api/auth/devices': [{ id: 'd1', client: 'Chrome on Linux', kind: 'browser', current: true, created_at: 1764720000, last_seen_at: 1764720000 }],
  '/api/app/pair': (req) => ({ address: new URLSearchParams(req.query).get('address'), modules, title: 'Connect your phone',
    steps: ['Open the Clearstream app on your phone.', 'Tap Scan QR and point the camera at this code.', 'Sign in there with your Clearstream account.'],
    note: "The code holds only this server's address, never a sign-in." }),
};
const button = () => [...document.querySelectorAll('.device-buttons button')].find((b) => /Connect your phone/.test(b.textContent));

test('Connect your phone loads phone.js only on its press and draws the server\'s code of this page\'s origin', { skip }, async () => {
  const b = await launch({ answers });
  try {
    await b.open('#/system');
    await b.waitFor(button, { what: 'the Connect your phone button' });
    assert.ok(!b.requests.some((r) => /phone\.js/.test(r.path)) && !b.requests.some((r) => r.path === '/api/app/pair'));
    await b.evaluate((src) => eval(src).click(), `(${button})()`);
    const shown = await b.waitFor(() => document.querySelector('dialog[open] .phone-qr') && {
      title: document.querySelector('dialog[open] h2').textContent,
      address: document.querySelector('dialog[open] .phone-address').textContent,
      steps: document.querySelectorAll('dialog[open] li').length,
      path: document.querySelector('dialog[open] .phone-qr path').getAttribute('d'),
      box: document.querySelector('dialog[open] .phone-qr').getAttribute('viewBox'),
      label: document.querySelector('dialog[open] .phone-qr').getAttribute('aria-label'),
    }, { what: 'the code dialog' });
    assert.deepEqual(b.requests.filter((r) => r.path === '/api/app/pair').map((r) => r.query), [`?address=${encodeURIComponent(ORIGIN)}`]);
    assert.equal(shown.title, 'Connect your phone');
    assert.equal(shown.address, ORIGIN);
    assert.equal(shown.steps, 3);
    assert.equal(shown.box, '-4 -4 29 29', 'a 4-module quiet zone');
    assert.equal(shown.label, `QR code of ${ORIGIN}`);
    assert.equal((shown.path.match(/M/g) || []).length, 21 + 20, 'one square per dark module');
    assert.match(shown.path, /^M0 0h1v1h-1zM1 0h1v1h-1z/);
    await b.evaluate(() => [...document.querySelectorAll('dialog[open] button')].find((x) => x.textContent === 'Done').click());
    await b.waitFor(() => !document.querySelector('dialog .phone-qr'), { what: 'the dialog gone' });
  } finally {
    await b.close();
  }
});

test('a refused address says the server\'s words and draws nothing', { skip }, async () => {
  const c = await launch({ answers: { ...answers, '/api/app/pair': reply(400, { detail: "This page's address can't be shown as a code." }) } });
  try {
    await c.open('#/system');
    await c.waitFor(button, { what: 'the Connect your phone button' });
    await c.evaluate((src) => eval(src).click(), `(${button})()`);
    await c.waitFor(() => /can.t be shown as a code/.test(document.body.innerText), { what: 'the server\'s words' });
    assert.equal(await c.evaluate(() => !!document.querySelector('.phone-qr')), false);
  } finally {
    await c.close();
  }
});

test('inside the iPhone app\'s web view Settings offers no Connect your phone', { skip }, async () => {
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    await b.evaluate(() => { window.ReactNativeWebView = { postMessage() {} }; location.hash = '#/system'; });
    await b.waitFor(() => document.querySelector('.device-buttons'), { what: 'the Devices card' });
    assert.equal(await b.evaluate((src) => !!eval(src), `(${button})()`), false);
  } finally {
    await b.close();
  }
});
