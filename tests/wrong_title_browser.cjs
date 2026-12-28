'use strict';
// "Wrong title?" (docs/EPISODES.md "Wrong title?") in a real browser (headless Chrome; tests/sheet_browser.js), the page
// drawn for real so a ReferenceError shows.
// W1  A file the catalog doesn't know: its dialog searches the name we read by itself, a pick is sent and said, "Open
//     it" goes to the right title's page.
// W2  On a title's page: two shows' folders are fixed one at a time or together, "None of these" sends no title, and
//     Undo is still there once the page has no files left.
// W3  Refusals are said where the person looks, and nothing changes; an answer to an older search never replaces the
//     newer one's.
// W4  Someone who isn't an administrator never sees it, and nothing is asked.
// W5  At 320 and 390 px it stays inside the screen.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/wrong_title_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const URL = '/api/title-pick', session = { ...DEFAULTS['/api/auth/session'], admin: true };
const media = (id, rel_path) => ({ media: { id, title: rel_path, kind: 'video', rel_path, size: 1e8 } });
const film = { id: 'tt0000073', kind: 'movie', title: 'Harbour Lights', year: '2016', genres: [], cast: [], directors: [], poster: null };
const show = { id: 'tt0000050', kind: 'series', title: 'Harbour', year: '2020-2024', genres: [], cast: [], directors: [], poster: null, episodes: [] };
const read = { id: 22, kind: 'movie', name: 'Harbor Lites', year: '', folder: 'Films', files: 1, file: 'harbor.lites.mkv', pick: null };
const mine = (b) => b.requests.filter((r) => r.path.startsWith(URL) && r.method !== 'GET');
const page = (b) => b.evaluate(() => {
  window.box = () => document.querySelector('.wrong-title');
  window.press = (text) => [...window.box().querySelectorAll('button')].find((x) => x.textContent.includes(text)).click();
  window.unfold = () => { window.box().open = true; };
});

async function start(extra, { width = 390, admin = true, ratings = 'all', at = '#/library' } = {}) {
  const b = await launch({ viewport: { width, height: 844 }, mobile: width < 700, answers: {
    '/api/auth/session': { ...session, admin, ratings },
    '/api/library': { items: [{ name: 'Harbor Lites', key: 'movie:22', files: [media(22, 'Films/harbor.lites.mkv')], file_count: 1, kind: 'movie', year: '' }],
      total: 1, page: 1, page_size: 24, errors: [], stats: { files: 1, movies: 1, series: 0, contributors: [] } },
    '/api/entertainment/catalog': (req) => {
      const items = new URLSearchParams(req.query).get('kind') === 'movie' ? [film] : [show];
      return { items, total: 1, has_more: false, errors: [] };
    },
    [URL]: (req) => ({ groups: [{ ...read, pick: req.method === 'GET' ? null
      : req.body.id ? { kind: 'movie', id: film.id, title: film.title, year: film.year } : { kind: 'movie', id: '', title: '', year: '' } }] }),
    [URL + '/undo']: { groups: [read] },
    '/api/entertainment/title/movie/tt0000073': film,
    '/api/entertainment/availability/movie/tt0000073': { local: [], downloads: [], partial: false },
    ...extra } });
  await b.open(at);
  await page(b);
  return b;
}
const dialog = async (b) => {
  await b.waitFor(() => document.querySelector('#view-library .card button, #view-library button.card'), { what: 'the card' });
  await b.evaluate(() => document.querySelector('#view-library .card button, #view-library button.card').click());
  await b.waitFor(() => window.box(), { what: 'the control' });
};

test('W1. a file the catalog does not know gets its title from its own dialog', { skip }, async () => {
  const b = await start({});
  try {
    await dialog(b);
    assert.equal(b.requests.some((r) => r.path.startsWith(URL)), false, 'nothing is asked before it is opened');
    await b.evaluate(() => window.unfold());
    await b.waitFor(() => window.box().querySelectorAll('.hit').length === 2, { what: 'the search' });
    const seen = await b.evaluate(() => ({ q: window.box().querySelector('input').value, hits: [...window.box().querySelectorAll('.hit')].map((x) => x.textContent) }));
    assert.equal(seen.q, 'Harbor Lites');
    assert.match(seen.hits[0], /Harbour Lights.*Film · 2016/);
    assert.match(seen.hits[1], /Harbour.*Show · 2020/);
    const asked = b.requests.filter((r) => r.path.startsWith('/api/library')).length;
    await b.evaluate(() => window.press('Harbour Lights'));
    await b.waitFor(() => /shows as “Harbour Lights” \(2016\)/.test(window.box().textContent), { what: 'the new title' });
    assert.deepEqual(mine(b).map((r) => [r.method, r.body]), [['PUT', { ids: [22], kind: 'movie', id: 'tt0000073' }]]);
    assert.match(await b.evaluate(() => window.box().querySelector('[role=status]').textContent), /Changed for everyone/);
    assert.equal(await b.evaluate(() => document.activeElement.textContent), 'Open it');
    assert.ok(b.requests.filter((r) => r.path.startsWith('/api/library')).length > asked, 'the Library behind it is asked again');
    await b.evaluate(() => window.press('Open it'));
    await b.waitFor(() => /Harbour Lights/.test(document.querySelector('#title-dialog[open]')?.textContent ?? ''), { what: 'the title page' });
    assert.equal(await b.evaluate(() => document.querySelector('.collection-files')), null);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('W2. a title page: one folder or all of them, None of these, and Undo stays', { skip }, async () => {
  let local = [media(1, 'A/s01e01.mkv'), media(2, 'B/s01e01.mkv')];
  let groups = [{ id: 1, kind: 'series', name: 'Harbour', year: '', folder: 'A', files: 3, file: 's01e01.mkv', pick: null },
    { id: 2, kind: 'series', name: 'Harbour', year: '', folder: 'B', files: 1, file: 's01e01.mkv', pick: null }];
  const change = (pick) => (req) => {
    if (req.method !== 'GET') {
      groups = groups.map((g) => req.body.ids.includes(g.id) ? { ...g, pick } : g);
      local = pick ? [] : local;
    }
    return { groups: req.method === 'GET' ? groups : groups.filter((g) => req.body.ids.includes(g.id)) };
  };
  const b = await start({ '/api/entertainment/title/series/tt0000050': show,
    '/api/entertainment/availability/series/tt0000050': () => ({ local, downloads: [], downloads_error: null, network: null, indexing: false,
      checked_at: 0, version: 'v' + local.length, summary: { seasons: 0, ready: local.length, specials_ready: 0, missing: 0, downloading: 0, upcoming: 0, unknown: 0, total: 0, complete: false } }),
    [URL]: change({ kind: 'series', id: '', title: '', year: '' }), [URL + '/undo']: change(null) }, { at: '#/title/series/tt0000050' });
  try {
    await b.waitFor(() => window.box(), { what: 'the control' });
    await b.evaluate(() => window.unfold());
    await b.waitFor(() => window.box().querySelector('.hit'), { what: 'the search' });
    assert.deepEqual(await b.evaluate(() => [...window.box().querySelectorAll('option')].map((o) => o.textContent)), ['A (3 episodes)', 's01e01.mkv', 'All 2 of them']);
    assert.match(await b.evaluate(() => window.box().querySelector('.hit').textContent), /Show/, 'the kind we read comes first');
    await b.evaluate(() => { const s = window.box().querySelector('select'); s.value = '2'; s.dispatchEvent(new Event('change')); });
    await b.evaluate(() => window.press('None of these'));
    await b.waitFor(() => /file’s own name shows/.test(window.box().textContent), { what: 'none' });
    assert.deepEqual(mine(b)[0].body, { ids: [1, 2] });
    // The page now has no files. The control, and with it Undo, is still here.
    await b.waitFor(() => window.box()?.open && [...window.box().querySelectorAll('button')].some((x) => x.textContent === 'Undo'), { what: 'Undo' });
    assert.ok(b.requests.filter((r) => r.path.startsWith('/api/entertainment/availability/series')).length > 1, 'the page asks again what it has');
    await b.evaluate(() => window.press('Undo'));
    await b.waitFor(() => /Back to what the file name says/.test(window.box().textContent) && window.box().querySelector('form'), { what: 'the guess' });
    assert.deepEqual([mine(b)[1].path, mine(b)[1].body], [URL + '/undo', { ids: [1, 2] }]);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('W3. a refusal is said in place, and an older search never wins', { skip }, async () => {
  let late;
  const held = new Promise((r) => { late = r; });
  const b = await start({
    [URL]: (req) => req.method === 'GET' ? { groups: [read] } : reply(424, { detail: 'The catalog can’t be reached right now, so nothing changed. Try again shortly.' }),
    '/api/entertainment/catalog': async (req) => {
      const q = new URLSearchParams(req.query), old = q.get('q') === read.name;
      if (old) await held;
      return { items: q.get('kind') === 'movie' ? [{ ...film, title: old ? 'Old answer' : 'New answer' }] : [], total: 1, has_more: false, errors: [] };
    } });
  try {
    await dialog(b);
    await b.evaluate(() => window.unfold());
    await b.waitFor(() => window.box().querySelector('input'), { what: 'the search box' });
    await b.evaluate(() => { window.box().querySelector('input').value = 'harbour'; window.box().querySelector('form').requestSubmit(); });
    await b.waitFor(() => /New answer/.test(window.box().textContent), { what: 'the new answer' });
    late();
    await new Promise((r) => setTimeout(r, 1000)); // the held answers arrive
    assert.doesNotMatch(await b.evaluate(() => window.box().textContent), /Old answer/);
    await b.evaluate(() => window.press('New answer'));
    await b.waitFor(() => /nothing changed/.test(window.box().querySelector('[role=status]').textContent), { what: 'the refusal' });
    assert.equal(await b.evaluate(() => Boolean(window.box().querySelector('form'))), true, 'still there to try again');
  } finally { late(); await b.close(); }
});

for (const ratings of ['all', 'kids']) test(`W4. only an administrator has it: a member who sees ${ratings}`, { skip }, async () => {
  const b = await start({}, { admin: false, ratings });
  try {
    await b.waitFor(() => document.querySelector('#view-library .card button, #view-library button.card'), { what: 'the card' });
    await b.evaluate(() => document.querySelector('#view-library .card button, #view-library button.card').click());
    await b.waitFor(() => document.querySelector('.collection-files[open]'), { what: 'the dialog' });
    assert.equal(await b.evaluate(() => Boolean(window.box())), false);
    assert.equal(b.requests.some((r) => r.path.startsWith(URL)), false);
  } finally { await b.close(); }
});

for (const width of [320, 390]) test(`W5. inside the screen at ${width}`, { skip }, async () => {
  const b = await start({}, { width });
  try {
    await dialog(b);
    await b.evaluate(() => window.unfold());
    await b.waitFor(() => window.box().querySelector('.hit'), { what: 'the search' });
    const out = await b.evaluate(() => [...window.box().querySelectorAll('*')].filter((x) => x.getBoundingClientRect().right > innerWidth + 1).map((x) => x.className || x.tagName));
    assert.deepEqual(out, []);
    const { h, w } = await b.evaluate(() => { const r = window.box().querySelector('.hit').getBoundingClientRect(); return { h: r.height, w: r.width }; });
    assert.ok(h >= 44 && w > 200, `a result is a full-size press (${w}×${h})`);
  } finally { await b.close(); }
});
