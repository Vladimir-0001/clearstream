'use strict';
// Day 41 round 3 (review of #625 r2; docs/STREAMING.md "Day 41: round 3"), in real Chrome (tests/sheet_browser.js): a
// Next Up card is the signed-in account's alone. A failed next-up read keeps the last answer (an unchanged row stays
// put), and sign-out kept that answer and the row: account 2 signing in while next-up answered 429 drew account 1's card.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_nextup_browser.cjs. CS_STATIC_DIR=<a base tree's app/static>
// runs it on the base (it fails there). Skipped without Chrome or Chromium.
// N1  Sign out with A's Next Up card showing, sign in as B while next-up answers 429: no card of A's.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const UP = { title: { id: 'tt0000777', title: 'Sandbox Harbour', kind: 'series' }, show: 'Sandbox Harbour', after_media_id: 77,
  words: 'Next: S1 E4 · The Pier', status_words: 'Not on your NAS yet', played_at: 1e9 };

test('N1: account B never sees account A\'s Next Up card when its own next-up read fails', { skip, timeout: 60000 }, async () => {
  const who = { name: 'sbx-a' };
  let bAsked = 0;
  const identity = () => ({ authenticated: true, setup_required: false, username: who.name, csrf_token: `tok-${who.name}`, admin: false });
  const b = await launch({ answers: {
    '/api/auth/session': () => identity(),
    '/api/auth/logout': { ok: true },
    '/api/auth/login': () => { who.name = 'sbx-b'; return identity(); },
    '/api/playback': [],
    '/api/playback/next-up': () => (who.name === 'sbx-a' ? [UP] : (bAsked++, reply(429, { detail: 'Too many requests' }))),
  } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .card-next-up'), { what: "A's Next Up card" });
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await b.waitFor(() => document.querySelector('#login-form') && !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
    await b.evaluate(() => {
      document.querySelector('#login-user').value = 'sbx-b';
      document.querySelector('#login-pass').value = 'pw';
      document.querySelector('#login-form').requestSubmit();
    });
    await b.waitFor(() => document.querySelector('#menu-username')?.textContent === 'sbx-b', { what: 'B signed in' });
    for (const until = Date.now() + 10000; !bAsked && Date.now() < until;) await wait(100);
    assert.ok(bAsked >= 1, "B's next-up read went out (else this test checks nothing)");
    await wait(1000);
    const cards = await b.evaluate(() => [...document.querySelectorAll('#continue-shelf .card')].map((c) => c.getAttribute('aria-label') || c.textContent));
    assert.deepEqual(cards.filter((c) => /Sandbox Harbour/.test(c)), [], `B's Home shows A's Next Up card: ${cards.join(' | ')}`);
    assert.deepEqual((await b.errors()).filter((e) => !/429/.test(e)), []);
  } finally { await b.close(); }
});
