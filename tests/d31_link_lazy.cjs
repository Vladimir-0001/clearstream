'use strict';
// Lean, day 31 (docs/FRONTEND-PERFORMANCE.md "Day 31: pay back and settle"): Link a TV moved from app.js to
// app/static/link.js, imported when the page opens. The lead: it must still work first time from a cold start, with no
// wait a person sees. In headless Chrome (WebKit and the real TV flow: a fresh install, docs/FRONTEND-PERFORMANCE.md):
// a start never asks for link.js; a TV's code link opened cold asks to sign the TV in at once; typing a code formats it.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_link_lazy.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Math.floor(Date.now() / 1000);
const answers = {
  '/api/auth/device/lookup': (req) => (req.body?.user_code === 'K7Q-4M2'
    ? { client: 'Clearstream TV (webOS)', expires_in: 600, requested_at: now - 20, client_ip: null } : { detail: 'No such code' }),
  '/api/auth/device/approve': {},
};
const confirm = () => !document.querySelector('#link-confirm').hidden && document.querySelector('#link-confirm').innerText;

test('app.js no longer carries Link a TV; a start never asks for link.js', { skip }, async () => {
  assert.doesNotMatch(fs.readFileSync('app/static/app.js', 'utf8'), /function lookupLink\(|function formatUserCode\(/);
  const b = await launch({});
  try {
    await b.open('#/home');
    await b.evaluate(() => new Promise((r) => setTimeout(r, 1200)));
    assert.ok(!b.requests.some((r) => /link\.js/.test(r.path)));
  } finally {
    await b.close();
  }
});

test('a TV\'s code link opened cold asks to sign the TV in at once, and signs it in', { skip }, async () => {
  const b = await launch({ answers });
  try {
    const started = Date.now();
    await b.open('#/link?code=k7q4m2');
    const asked = await b.waitFor(confirm, { what: 'Sign in this device?' });
    const took = Date.now() - started;
    assert.match(asked, /Sign in this device\?[\s\S]*Clearstream TV \(webOS\)/);
    assert.ok(took < 4000, `asked ${took} ms after the cold start`);
    assert.equal(await b.evaluate(() => document.activeElement.textContent), 'Sign in', 'its Sign in button focused');
    await b.evaluate(() => document.activeElement.click());
    await b.waitFor(() => /Signed in/.test(document.querySelector('#link-confirm').innerText), { what: 'Signed in' });
    assert.ok(b.requests.some((r) => r.method === 'POST' && r.path === '/api/auth/device/approve' && r.body?.user_code === 'K7Q-4M2'));
  } finally {
    await b.close();
  }
});

test('typed by hand: the box takes the focus, formats the code, and looks it up', { skip }, async () => {
  const b = await launch({ answers });
  try {
    await b.open('#/link');
    await b.waitFor(() => document.activeElement?.id === 'link-code', { what: 'the code box focused' });
    await b.evaluate(() => { const i = document.querySelector('#link-code'); i.value = 'k7q4m2'; i.dispatchEvent(new Event('input', { bubbles: true })); });
    assert.equal(await b.evaluate(() => document.querySelector('#link-code').value), 'K7Q-4M2');
    await b.evaluate(() => document.querySelector('#link-form').requestSubmit()); // Enter, or Go on a phone's keyboard
    await b.waitFor(confirm, { what: 'Sign in this device?' });
    assert.equal(await b.evaluate(() => location.pathname), '/', 'never a page load from the form');
    await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r)))));
    assert.equal(await b.evaluate(() => document.activeElement.textContent), 'Sign in', 'the review of #395, B2: <body>, the hidden box counted');
  } finally {
    await b.close();
  }
});

test('link.js fails to load: the page says so, and Try again brings the form back (the review of #395, S1)', { skip }, async () => {
  const failing = { ...answers, '/static/link.js': () => { delete failing['/static/link.js']; return reply(503, { detail: 'Starting' }); } };
  const b = await launch({ answers: failing });
  try {
    await b.open('#/link');
    const card = await b.waitFor(confirm, { what: 'the card' });
    assert.match(card, /Couldn’t load Link a TV[\s\S]*Check the connection to Clearstream[\s\S]*Try again/);
    assert.doesNotMatch(card, /dynamically imported|Failed to fetch/, 'plain words (S3)');
    assert.equal(await b.evaluate(() => document.querySelector('#link-form').hidden), true);
    await b.evaluate(() => [...document.querySelectorAll('#link-confirm button')].find((x) => x.textContent.includes('Try again')).click());
    await b.waitFor(() => !document.querySelector('#link-form').hidden && document.querySelector('#link-confirm').hidden, { what: 'the form, on Try again' });
    await b.evaluate(() => { const i = document.querySelector('#link-code'); i.value = 'k7q4m2'; i.dispatchEvent(new Event('input')); });
    assert.equal(await b.evaluate(() => document.querySelector('#link-code').value), 'K7Q-4M2', 'link.js wired');
  } finally {
    await b.close();
  }
});

test('a code typed and sent before link.js comes is kept and looked up (the review of #395, S4)', { skip }, async () => {
  const slow = { ...answers, '/static/link.js': () => new Promise((r) => setTimeout(() => r(text(fs.readFileSync('app/static/link.js'), 'text/javascript')), 2000)) };
  const b = await launch({ answers: slow });
  try {
    await b.open('#/link');
    await b.evaluate(() => { const i = document.querySelector('#link-code'); i.focus(); i.value = 'k7q4m2'; document.querySelector('#link-form').requestSubmit(); });
    assert.match(await b.waitFor(confirm, { what: 'Sign in this device?' }), /Clearstream TV \(webOS\)/, 'before: swallowed, then the box cleared');
    assert.ok(b.requests.some((r) => r.path === '/api/auth/device/lookup' && r.body?.user_code === 'K7Q-4M2'));
  } finally {
    await b.close();
  }
});
