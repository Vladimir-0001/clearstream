// Real app shell, with synthetic household answers and no external requests.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, DEFAULTS } = require('./sheet_browser.js');

const episode = n => ({ name: 'Episode ' + n, size: 1000000000, episode: n, pick: 'file' + n, last: null });
const season = { name: 'Season 1', size: 3000000000, children: [episode(1), { ...episode(2), sharing: true }, episode(3)], last: null };
const show = { name: 'Drift', size: season.size, children: [season], suggested: true, last: null };
const film = { name: 'Lake', size: 2000000000, partway: 2, in_use: true, last: Math.floor(Date.now() / 86400000) - 4 };
for (const width of [1280, 390]) test('Review your library at ' + width, { skip: !chrome() }, async () => {
  const picks = [];
  const b = await launch({ viewport: { width, height: 820 }, mobile: width < 500, answers: {
    '/api/auth/session': { ...DEFAULTS['/api/auth/session'], admin: true },
    '/api/library': { ...DEFAULTS['/api/library'], errors: [], stats: { contributors: [], movies: 1, series: 1 } },
    '/api/caretaker/library': req => {
      if (req.method === 'POST') { picks.push(req.body.pick); return { action: picks.length }; }
      return { titles: [show, film], held: [], keep_days: 7, enabled: true };
    },
  } });
  // Each list fills in after its toggle event and moves the row's own box, so wait for it before the next click.
  const openSeason = async () => {
    const shown = label => b.waitFor(sel => !!document.querySelector(sel), {}, `.prune [aria-label="${label}"]`);
    await b.click('.prune summary');
    await shown('Select Season 1');
    await b.click('.prune details details summary');
    await shown('Select Episode 3');
  };
  try {
    await b.open('#/library');
    await b.waitFor(() => document.querySelector('#library-overview .library-summary:not(.is-pending)'));
    assert.equal(b.requests.some(r => r.path === '/api/caretaker/library'), false);
    assert.ok(await b.evaluate(() => !!document.querySelector('#manage-library')), 'administrator can open Manage library');
    await b.click('#manage-library');
    await b.waitFor(() => document.querySelector('.prune')?.textContent.includes('2 people are partway through'));
    await openSeason();
    await b.click('.prune [aria-label="Select Season 1"]');
    await b.waitFor(() => document.querySelectorAll('.prune input:checked').length === 5);
    // A download still being shared says so before and after it is chosen; choosing nothing shared never mentions it.
    const sharing = () => b.evaluate(() => [...document.querySelectorAll('.prune main .row:not(:has(.row))')].map(el => el.textContent)
      .filter(text => text.includes('Sharing')));
    const listed = await sharing();
    assert.equal(listed.length, 1);
    assert.match(listed[0], /Episode 2/);
    await b.click('.prune [aria-label="Select Season 1"]');
    await b.click('.prune [aria-label="Select Episode 3"]');
    await b.click('.prune .review');
    assert.equal(await b.evaluate(() => document.querySelector('.prune main').textContent.search(/Sharing|false/)), -1);
    await b.click('.prune footer button');
    await openSeason();
    await b.waitFor(() => document.querySelector('.prune [aria-label="Select Episode 3"]')?.checked);
    await b.click('.prune [aria-label="Select Episode 3"]');
    await b.evaluate(() => {
      const first = document.querySelector('.prune [aria-label="From episode"]');
      first.value = '2';
      first.dispatchEvent(new Event('change'));
    });
    assert.ok(await b.evaluate(() => [...document.querySelectorAll('.prune .range select')].every(el =>
      el.clientWidth >= 56 && parseFloat(getComputedStyle(el).paddingRight) >= 24)));
    await b.click('.prune .range-pick');
    assert.deepEqual(picks, []);
    assert.ok(await b.evaluate(() => [...document.querySelectorAll('.prune,.prune main')].every(el => el.scrollWidth <= el.clientWidth + 1)));
    await b.click('.prune .review');
    const asked = await b.evaluate(() => document.querySelector('.prune main').textContent);
    assert.match(asked, /Copies marked Sharing stop being shared when their space is freed\./);
    assert.match(asked, /Episode 2 · Sharing/);
    assert.doesNotMatch(asked, /Episode 3 · Sharing/);
    assert.deepEqual(picks, []);
    await b.click('.prune .confirm');
    await b.waitFor(() => document.querySelector('.prune')?.textContent.includes('Set aside 2'));
    assert.deepEqual(picks, ['file2', 'file3']);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('Members never load household use', { skip: !chrome() }, async () => {
  const b = await launch({ answers: {
    '/api/library': { ...DEFAULTS['/api/library'], errors: [], stats: { contributors: [], movies: 1, series: 1 } },
  } });
  try {
    await b.open('#/library');
    await b.waitFor(() => document.querySelector('#library-overview .library-summary:not(.is-pending)'));
    assert.equal(await b.evaluate(() => !!document.querySelector('#manage-library,.prune')), false);
    assert.equal(b.requests.some(r => r.path.startsWith('/api/caretaker')), false);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
