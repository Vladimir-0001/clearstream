'use strict';
// Day 41 round 4 (review of #625 r3; docs/STREAMING.md "Day 41: round 4"), in real Chrome (tests/sheet_browser.js): one
// session generation. Sign-out and sign-in each start a new one; a request, card or button from an earlier one never
// renders, signs anybody out, or sends a write with the next person's CSRF token.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_isolation_browser.cjs. CS_STATIC_DIR=<a base tree's app/static>
// runs it on the base (both fail there). Skipped without Chrome or Chromium.
// I1  A hides a Library Continue card, signs out, B signs in with B's Library held: A's card and its Undo are gone,
//     and clicking A's (detached) Undo sends no restore, no write with B's token.
// I2  A's Hide is held, A signs out and signs in again (the same username), then the Hide answers 401: still signed in.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const held = () => { let release; const promise = new Promise((r) => { release = r; }); return { promise, release }; };
const MEDIA = { id: 78636, title: 'Paper.Club.1999.mkv', kind: 'video', mime: 'video/x-matroska', size: 2e9, mtime: 1796670000,
  rel_path: 'Paper.Club.mkv', has_poster: false };
const LIBRARY = {
  total: 1, page: 1, page_size: 24, errors: [], downloads_available: true, stats: { series: 0, movies: 1, contributors: [] },
  items: [{ key: 'movie:78636', kind: 'movie', name: 'Paper club', year: '1999', title: null, file_count: 1, size: 2e9,
    mtime: 1796670000, added_by: [], resume: { media: MEDIA, position: 1420, duration: 8000 }, files: [{ media: MEDIA }],
    summary: { ready: 1, missing: 0 } }],
};
const token = (r) => Object.entries(r.headers || {}).find(([k]) => k.toLowerCase() === 'x-csrf-token')?.[1];

function site(who, extra) {
  const identity = () => ({ authenticated: true, setup_required: false, username: who.name, csrf_token: `tok-${who.name}-${who.n}`, admin: false });
  return {
    '/api/auth/session': () => identity(),
    '/api/auth/logout': { ok: true },
    '/api/auth/login': (req) => { who.name = req.body?.username || who.name; who.n += 1; return identity(); },
    // Continue comes from this viewer's playback. B has no watch point.
    '/api/playback': () => who.name === 'sbx-a' ? [LIBRARY.items[0].resume] : [],
    '/api/playback/next-up': [],
    ...extra,
  };
}
async function signOutAndIn(b, name) {
  await b.evaluate(() => document.querySelector('#logout-btn').click());
  await b.waitFor(() => document.querySelector('#login-form') && !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
  await b.evaluate((n) => {
    document.querySelector('#login-user').value = n;
    document.querySelector('#login-pass').value = 'pw';
    document.querySelector('#login-form').requestSubmit();
  }, name);
  await b.waitFor((n) => document.querySelector('#menu-username')?.textContent === n, { what: `${name} signed in` }, name);
}

test('I1: after A signs out and B signs in, A\'s Library card is gone and its Undo restores nothing as B', { skip, timeout: 60000 }, async () => {
  const who = { name: 'sbx-a', n: 0 }, bLibrary = held();
  let bAsked = 0;
  const b = await launch({ answers: site(who, {
    '/api/library': () => (who.name === 'sbx-a' ? LIBRARY : (bAsked++, bLibrary.promise)),
    '/api/playback/78636': reply(204),
    '/api/playback/78636/restore': reply(204),
  }) });
  try {
    await b.open('#/library');
    await b.waitFor(() => document.querySelector('#library-grid .library-continue .card-remove'), { what: "A's Continue card" });
    await b.evaluate(() => document.querySelector('#library-grid .library-continue .card-remove').click());
    await b.waitFor(() => (window.__undo = document.querySelector('#library-grid .continue-hidden button')), { what: "A's Undo" });
    const before = b.requests.length;
    await signOutAndIn(b, 'sbx-b');
    await b.evaluate(() => { location.hash = '#/library'; });
    for (const until = Date.now() + 10000; !bAsked && Date.now() < until;) await wait(100);
    assert.ok(bAsked >= 1, "B's Library read went out and is held (else this test checks nothing)");
    await wait(500);
    const shown = await b.evaluate(() => document.querySelector('#library-grid').textContent);
    assert.doesNotMatch(shown, /Paper club|Hidden/, `B's Library shows A's card: ${shown.slice(0, 200)}`);
    await b.evaluate(() => window.__undo.click()); // a tap that was already on its way
    await wait(1000);
    const after = b.requests.slice(before);
    assert.deepEqual(after.filter((r) => /restore/.test(r.path)).map((r) => `${r.method} ${r.path}`), [], "A's Undo restored as B");
    assert.deepEqual(after.filter((r) => r.method !== 'GET' && !r.path.startsWith('/api/auth/') && /sbx-b/.test(token(r) || ''))
      .map((r) => `${r.method} ${r.path}`), [], "a write of A's carried B's token");
  } finally { bLibrary.release(LIBRARY); await b.close(); }
});

test('I2: A\'s late 401 from before signing out and in again does not sign the new session out', { skip, timeout: 60000 }, async () => {
  const who = { name: 'sbx-a', n: 0 }, hide = held();
  let hid = 0;
  const b = await launch({ answers: site(who, {
    '/api/library': () => LIBRARY,
    '/api/playback/78636': () => (hid++, hide.promise),
  }) });
  try {
    await b.open('#/library');
    await b.waitFor(() => document.querySelector('#library-grid .library-continue .card-remove'), { what: "A's Continue card" });
    await b.evaluate(() => document.querySelector('#library-grid .library-continue .card-remove').click());
    for (const until = Date.now() + 5000; !hid && Date.now() < until;) await wait(50);
    assert.equal(hid, 1, 'the Hide went out and is held');
    await signOutAndIn(b, 'sbx-a');
    hide.release(reply(401, { detail: 'Not signed in' }));
    await wait(1500);
    const out = await b.evaluate(() => !document.querySelector('#view-login').hidden || document.body.dataset.auth === 'out');
    assert.equal(out, false, "the old session's 401 signed the new one out");
  } finally { hide.release(reply(401, {})); await b.close(); }
});
