'use strict';
// Day 31: the first-run guide (docs/SETUP.md "The first-run setup"). The real web app in headless Chrome: a new
// install's administrator (the session's `firstrun`) gets the guide from its own file, steps through it (the language,
// the library folders as the scan saw them, read only; the readings, a health check on the last page) and ends on
// Search; anyone else, and an
// install that had its administrator, never downloads it. At a laptop's and a phone's size.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_firstrun.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true, language: 'en',
  languages: ['en', 'de', 'fr'], firstrun: true };
const STEPS = ['account', 'library', 'sources', 'downloads', 'outside', 'keys', 'ready'].map((id, i) => ({ id, title: `Title ${id}`, text: `Text ${i}` }));
STEPS[0].title = 'Welcome to Clearstream';
const VIEW = () => ({ steps: STEPS, pending: true, libraries: [{ name: 'Films', state: 'ready', words: 'Ready: 12 files in your library.' }, { name: 'Shows', state: 'held', words: '30 files went missing here at once, so they\'re kept for now.' }],
  downloads: { state: 'ok', words: 'The download client is connected.' }, vpn: { id: 'connector-vpn', name: 'VPN', state: 'off', words: 'No VPN.' },
  outside: [{ id: 'connector-tailscale', name: 'Tailscale', state: 'off', words: 'Not set up.' }],
  keys: [{ name: 'tmdb', label: 'TMDB', use: 'Posters', ready: false, without: 'Without it, fewer pictures.' }],
  // Day 32 (docs/SOURCES.md): "Where films come from"
  sources: [{ id: 'internet_archive', name: 'Internet Archive', public: true, on: true, local: false, kind: 'public', words: 'Public-domain films.' },
    { id: 'catalog_local_index', name: 'Local index', public: false, on: true, local: true, kind: 'local', words: 'Not set up: nothing answers at this address.' }],
  working: 1, grab: { state: 'ok', words: 'Get & play asks Internet Archive.' } });
const answers = (session) => ({
  '/api/auth/session': session,
  '/api/firstrun': VIEW,
  '/api/firstrun/done': { pending: false }, '/api/sources/public/internet_archive': {}, '/api/firstrun/again': { pending: true },
  '/api/auth/language': (req) => ({ ...ADMIN, language: req.body?.language, firstrun: false }),
});
const dialog = () => document.querySelector('dialog.firstrun-modal[open]');
const page = () => { const d = document.querySelector('dialog.firstrun-modal[open]'); return d && { step: d.querySelector('.firstrun-step').textContent, title: d.querySelector('h2').textContent }; };
const press = (b, words) => b.evaluate((w) => [...document.querySelectorAll('dialog.firstrun-modal[open] button, dialog.firstrun-modal[open] a')]
  .find((x) => x.textContent === w).click(), words);

for (const [size, viewport, mobile] of [['a laptop', { width: 1280, height: 800 }, false], ['a phone', { width: 390, height: 844 }, true]]) {
  test(`on ${size}: a new install's administrator walks the guide and ends on Search`, { skip }, async () => {
    const b = await launch({ answers: answers(ADMIN), viewport, mobile });
    try {
      await b.open('#/home');
      assert.deepEqual(await b.waitFor(page, { what: 'the guide' }), { step: 'Step 1 of 7', title: 'Welcome to Clearstream' });
      assert.equal(await b.evaluate(() => document.activeElement.textContent), 'Welcome to Clearstream', 'the focus on its heading');
      const fits = await b.evaluate(() => { const r = document.querySelector('dialog.firstrun-modal').getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth; });
      assert.ok(fits, 'within the screen');
      await b.evaluate(() => { const s = document.querySelector('dialog.firstrun-modal select'); s.value = 'de'; s.dispatchEvent(new Event('change')); });
      await press(b, 'Next');
      assert.equal((await b.waitFor(page, { what: 'page 2' })).step, 'Step 2 of 7');
      // Read only (the review of #394): the scan's words, no button that changes a folder.
      assert.match(await b.evaluate(() => document.querySelector('dialog.firstrun-modal[open]').innerText), /Ready: 12 files[\s\S]*kept for now/);
      assert.equal(await b.evaluate(() => [...document.querySelectorAll('dialog.firstrun-modal[open] .firstrun-row button')].length), 0, 'before: Mark as my library');
      await press(b, 'Next');
      // Day 32: the sources, the public-domain one kept or turned off in one click, a local index nobody set up said so.
      assert.equal((await b.waitFor(page, { what: 'page 3' })).title, 'Title sources');
      assert.match(await b.evaluate(() => document.querySelector('dialog.firstrun-modal[open]').innerText), /Internet Archive[\s\S]*Not set up/);
      await press(b, 'Turn off');
      await b.waitFor(() => document.querySelector('dialog.firstrun-modal[open] h2')?.textContent === 'Title sources', { what: 'the page drawn again' });
      for (let i = 0; i < 4; i++) await press(b, 'Next');
      assert.deepEqual(await b.waitFor((f) => { const p = (0, eval)(f)(); return p?.step === 'Step 7 of 7' && p; }, { what: 'the last page' }, `(${page})`),
        { step: 'Step 7 of 7', title: 'Title ready' });
      await press(b, 'Find something to watch');
      await b.waitFor(() => !document.querySelector('dialog.firstrun-modal') && location.hash === '#/search', { what: 'Search, the guide closed' });
      // The cursor in the search box (the page's on a phone, the bar's wider), after route()'s own move (focusWhenSettled).
      await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r)))));
      assert.equal(await b.evaluate(() => document.activeElement?.id), mobile ? 'search-page-q' : 'global-q', 'the search box focused');
      const asked = b.requests.map((r) => `${r.method} ${r.path}`);
      assert.ok(asked.includes('PUT /api/auth/language'), 'the language saved');
      assert.ok(!asked.some((r) => /marker/.test(r)), 'nothing asked to change a folder');
      assert.ok(asked.includes('PUT /api/sources/public/internet_archive'), 'the one click');
      assert.equal(asked.filter((r) => r === 'GET /api/firstrun').length, 3, 'read again after the click and on the last page');
      assert.ok(asked.includes('POST /api/firstrun/done'), 'done: not again by itself');
    } finally {
      await b.close();
    }
  });
}

test('Skip setup ends it; closing it (Esc) leaves it for the next start', { skip }, async () => {
  const b = await launch({ answers: answers(ADMIN) });
  try {
    await b.open('#/home');
    await b.waitFor(page, { what: 'the guide' });
    await b.key('Escape');
    await b.waitFor(() => !document.querySelector('dialog.firstrun-modal'), { what: 'closed' });
    assert.ok(!b.requests.some((r) => r.path === '/api/firstrun/done'), 'Esc: not done, it opens again next time');
  } finally {
    await b.close();
  }
  const c = await launch({ answers: answers(ADMIN) });
  try {
    await c.open('#/home');
    await c.waitFor(page, { what: 'the guide' });
    await press(c, 'Skip setup');
    await c.waitFor(() => !document.querySelector('dialog.firstrun-modal'), { what: 'closed' });
    assert.ok(c.requests.some((r) => r.method === 'POST' && r.path === '/api/firstrun/done'), 'Skip setup: done');
  } finally {
    await c.close();
  }
});

for (const [who, session] of [['a member', { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false }],
  ['an install that had its administrator', { ...ADMIN, firstrun: false }]]) {
  test(`${who} never downloads the guide`, { skip }, async () => {
    const b = await launch({ answers: answers(session) });
    try {
      await b.open('#/home');
      await b.evaluate(() => new Promise((r) => setTimeout(r, 1500)));
      assert.ok(!b.requests.some((r) => /firstrun/.test(r.path)), 'nothing asked');
      assert.equal(await b.evaluate(() => [...document.querySelectorAll('script')].some((s) => /firstrun/.test(s.src))), false);
    } finally {
      await b.close();
    }
  });
}
