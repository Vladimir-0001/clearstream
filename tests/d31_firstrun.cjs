'use strict';
// Day 31: the first-run guide (docs/SETUP.md "The first-run setup"). The real web app in headless Chrome: a new
// install's administrator (the session's `firstrun`) gets the guide from its own file, steps through it (the language,
// the library folders as the scan saw them, read only; the readings, a health check on the last page) and ends on
// Search; anyone else, and an
// install that had its administrator, never downloads it. With the free films on it ends at them, on Home
// (docs/NEWCOMER-TEST.md, finding 8). At a laptop's and a phone's size.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_firstrun.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true, language: 'en',
  languages: ['en', 'de', 'fr'], firstrun: true };
const STEPS = ['account', 'library', 'sources', 'downloads', 'outside', 'keys', 'ready'].map((id, i) => ({ id, title: `Title ${id}`, text: `Text ${i}` }));
STEPS[0].title = 'Welcome to Static';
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
      assert.deepEqual(await b.waitFor(page, { what: 'the guide' }), { step: 'Step 1 of 7', title: 'Welcome to Static' });
      assert.equal(await b.evaluate(() => document.activeElement.textContent), 'Welcome to Static', 'the focus on its heading');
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

test('with the free films on, the last page leads to them on Home', { skip }, async () => {
  const b = await launch({ answers: { ...answers(ADMIN), '/api/firstrun': { ...VIEW(), free: true } }, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/search');
    await b.waitFor(page, { what: 'the guide' });
    for (let i = 0; i < 6; i++) await press(b, 'Next');
    await b.waitFor((f) => (0, eval)(f)()?.step === 'Step 7 of 7', { what: 'the last page' }, `(${page})`);
    await press(b, 'Watch a free film');
    await b.waitFor(() => !document.querySelector('dialog.firstrun-modal') && ['#/', '#/home'].includes(location.hash), { what: 'Home, the guide closed' });
    assert.ok(b.requests.some((r) => r.method === 'POST' && r.path === '/api/firstrun/done'), 'done: not again by itself');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// docs/NEWCOMER-TEST.md: films of the household's own hide Home's free ones, so the last page leads to what plays.
test('with films of its own and nothing to fetch yet, the last page leads to them in the library', { skip }, async () => {
  const b = await launch({ answers: { ...answers(ADMIN), '/api/firstrun': { ...VIEW(), free: false, own: true } }, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/search');
    await b.waitFor(page, { what: 'the guide' });
    for (let i = 0; i < 6; i++) await press(b, 'Next');
    await b.waitFor((f) => (0, eval)(f)()?.step === 'Step 7 of 7', { what: 'the last page' }, `(${page})`);
    await press(b, 'Play your files');
    await b.waitFor(() => !document.querySelector('dialog.firstrun-modal') && location.hash === '#/library', { what: 'the library, the guide closed' });
    assert.ok(b.requests.some((r) => r.method === 'POST' && r.path === '/api/firstrun/done'), 'done: not again by itself');
  } finally {
    await b.close();
  }
});

// Day 44: another drive for the films, before the first download (app/routers/drives.py, tests/test_d44_drives.py).
for (const [size, viewport, mobile] of [['a laptop', { width: 1280, height: 800 }, false], ['a phone', { width: 390, height: 844 }, true]]) {
  test(`on ${size}: the library page connects another drive and waits for Static to start again`, { skip }, async () => {
    const asked = [];
    let full = true, starting = 0, moved = false;
    const LIST = { offered: true, connected: null, because: null, drives: [{ name: 'Films', id: '1A2B-3C4D', words: '1.5 TB free of 2.0 TB (ext4)' },
      { name: '<b>Old</b>', id: '7-7', words: '500 GB in all (exfat)' }], others: [{ name: 'Safe', words: '1.0 TB: it is locked with encryption.' }] };
    const b = await launch({ viewport, mobile, answers: { ...answers(ADMIN),
      '/api/firstrun': () => (starting-- > 0 ? reply(502, { detail: 'starting' }) : { ...VIEW(), drives: !moved, ...(moved ? { libraries: [{ name: 'Films', state: 'ready', words: 'Ready: 3 files in your library.' }] } : {}) }),
      '/api/admin/drives': (req) => {
        if (req.method === 'GET') return LIST;
        asked.push(req.body);
        if (full) { full = false; return reply(409, { detail: 'Another drive called Films is plugged in too. Unplug one of them.' }); }
        moved = true; starting = 1;
        return { name: 'Films' };
      } } });
    const words = () => document.querySelector('dialog.firstrun-modal[open]').innerText;
    try {
      await b.open('#/home');
      await b.waitFor(page, { what: 'the guide' });
      assert.ok(!b.requests.some((r) => r.path === '/api/admin/drives'), 'no drive is woken before its page');
      await press(b, 'Next');
      await b.waitFor(() => document.querySelector('button[aria-label="Use the drive Films"]:not(:disabled)'), { what: 'the drives' });
      assert.match(await b.evaluate(words), /own disk[\s\S]*Films\n+1\.5 TB free[\s\S]*<b>Old<\/b>[\s\S]*Safe\n+1\.0 TB: it is locked/);
      assert.equal(await b.evaluate(() => [...document.querySelectorAll('dialog.firstrun-modal button')].filter((x) => x.textContent === 'Use this drive').length), 2, 'none for the locked one');
      assert.ok(await b.evaluate(() => { const d = document.querySelector('dialog.firstrun-modal'); return d.scrollWidth <= d.clientWidth && document.documentElement.scrollWidth <= innerWidth; }), 'fits');
      const use = () => b.evaluate(() => document.querySelector('button[aria-label="Use the drive Films"]').click());
      await use();
      await b.waitFor(() => /Unplug one of them/.test(document.querySelector('dialog.firstrun-modal[open] [role=status]').textContent)
        && document.querySelector('button[aria-label="Use the drive Films"]:not(:disabled)'), { what: "the helper's words, and the button again" });
      await use();
      await b.waitFor(() => /3 files in your library/.test(document.querySelector('dialog.firstrun-modal[open]').innerText), { what: 'the page after the start' });
      assert.doesNotMatch(await b.evaluate(words), /Use this drive|own disk/);
      assert.equal((await b.evaluate(page)).step, 'Step 2 of 7', 'still on its page');
      assert.match(await b.evaluate(() => document.body.innerText + [...document.querySelectorAll('.toast')].map((t) => t.textContent)), /New films go to the drive Films\./);
      assert.deepEqual(asked, [{ id: '1A2B-3C4D' }, { id: '1A2B-3C4D' }]);
    } finally {
      await b.close();
    }
  });
}

test('no drive, a reason, a helper that has ended or is silent: said in words, and Look again asks again', { skip }, async () => {
  const says = [{ offered: true, connected: null, because: null, drives: [], others: [] },
    { offered: true, connected: null, because: 'this system starts without systemd', drives: [], others: [] },
    { offered: true, connected: null, because: null, drives: [], others: [], ended: 'The list of drives has turned itself off: run sh install.sh --offer-drives' },
    reply(409, { detail: "The computer's drive service doesn't answer." }), { offered: true, connected: 'Films', because: null, drives: [], others: [] }];
  const b = await launch({ answers: { ...answers(ADMIN), '/api/firstrun': { ...VIEW(), drives: true }, '/api/admin/drives': () => says.shift() } });
  const said = (re) => b.waitFor((r) => new RegExp(r).test(document.querySelector('dialog.firstrun-modal[open]')?.innerText)
    && [...document.querySelectorAll('dialog.firstrun-modal button')].some((x) => x.textContent === 'Look again' && !x.disabled), { what: re }, re);
  try {
    await b.open('#/home');
    await b.waitFor(page, { what: 'the guide' });
    await press(b, 'Next');
    for (const re of ['Plug one in, then press Look again', 'here: this system starts without systemd\\.', 'has turned itself off: run sh install.sh --offer-drives', "service doesn't answer", 'Connected, but Static']) {
      await said(re);
      if (says.length) await press(b, 'Look again');
    }
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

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
