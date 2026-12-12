// Day 7, stall team (docs/PERFORMANCE.md "Day 7: sign-in during a disk stall"): what the sign-in form says when the
// NAS's disk stalled longer than the sign-in's write waits. The whole real web app in headless Chrome
// (tests/sheet_browser.js), the API answers canned here, real clicks.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d7_stall.cjs. Skipped without Chrome or Chromium.
// 1  503 with reason "disk": the server's words, not "The server had a problem"; the password stays and the button
//    is ready for another try, which then signs in;
// 2  a 503 without that reason (a proxy, say) still says the server had a problem: nothing blames the disk unasked.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const SIGNED_OUT = { authenticated: false, setup_required: false, username: null, csrf_token: null, admin: false };
const SIGNED_IN = { authenticated: true, setup_required: false, username: 'rowan', csrf_token: 'csrf-b', admin: false };
// The server's words (app/routers/auth.py DISK_BUSY).
const DISK_BUSY = 'Your library is busy writing to its disk. Try again in a moment.';

async function signInForm(answer) {
  const b = await launch({ answers: { '/api/auth/session': SIGNED_OUT, '/api/auth/login': answer } });
  const loaded = new Promise((resolve) => setTimeout(resolve, 0));
  await b.send('Page.navigate', { url: 'http://clearstream.test/#/home' });
  await loaded;
  await b.waitFor(() => document.querySelector('#view-login:not([hidden]) #login-form'), { what: 'the sign-in form' });
  await b.evaluate(() => { document.querySelector('#login-user').value = 'rowan'; document.querySelector('#login-pass').value = 'a-password-1234'; });
  return b;
}
const shown = (b) => b.evaluate(() => ({
  error: document.querySelector('#login-error').textContent,
  button: document.querySelector('#login-form button[type=submit]').textContent.trim(),
  busy: document.querySelector('#login-form button[type=submit]').hasAttribute('aria-disabled'),
  password: document.querySelector('#login-pass').value,
}));

test('1. a sign-in the busy disk couldn\'t save says so, and the next try signs in', { skip }, async () => {
  let tries = 0;
  const b = await signInForm(() => {
    tries++;
    return tries === 1 ? reply(503, { detail: DISK_BUSY, retry_after: 5, reason: 'disk', request_id: 'r1' })
      : reply(200, SIGNED_IN);
  });
  try {
    await b.click('#login-form button[type=submit]');
    await b.waitFor(() => document.querySelector('#login-error').textContent, { what: 'the error line' });
    const first = await shown(b);
    assert.equal(first.error, DISK_BUSY);
    assert.equal(first.button, 'Sign in');
    assert.equal(first.busy, false, 'ready for another try');
    assert.equal(first.password, 'a-password-1234', 'the right password is kept');
    await b.click('#login-form button[type=submit]');
    await b.waitFor(() => document.querySelector('#view-login')?.hidden, { what: 'signed in' });
    assert.equal(tries, 2);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('2. a 503 without the disk reason still says the server had a problem', { skip }, async () => {
  const b = await signInForm(() => reply(503, { detail: 'Service Unavailable' }));
  try {
    await b.click('#login-form button[type=submit]');
    await b.waitFor(() => document.querySelector('#login-error').textContent, { what: 'the error line' });
    assert.equal((await shown(b)).error, 'The server had a problem. Try again.');
  } finally {
    await b.close();
  }
});
