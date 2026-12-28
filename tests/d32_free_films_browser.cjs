'use strict';
// Day 32 round 2 (docs/FREE-FILMS.md) in a real browser (headless Chrome, tests/sheet_browser.js): the pages a stranger
// meets render with no page error, because the free films' code (Home's shelf, the title sheet's Play line and the
// free branch of Play) is only ever reached with the server's `free` answers, which no other browser test gives.
// F1  Home on a fresh install: the setup hero in words, then the shelf of free films with their licence and credit.
// F1b A free film that's ready to play has its ribbon and no library check over it.
// F2  The title sheet of a free film says what it is and Play fetches it over HTTPS, then plays the library copy.
// F3  The hero's "Not interested" shows a visible focus ring for the keyboard (round 2 of the desk's review).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_free_films_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const BBB = 'tt1254207';
const FILMS = [
  { id: BBB, kind: 'movie', title: 'Big Buck Bunny', year: '2008', poster: null, backdrop: null, state: 'available',
    reason: 'CC BY 3.0 · © Blender Foundation · 2008', licence: 'CC BY 3.0 · © Blender Foundation', source_url: 'https://archive.org/details/BigBuckBunny_124' },
  { id: 'tt0037638', kind: 'movie', title: 'Detour', year: '1945', poster: null, backdrop: null, state: 'available',
    reason: 'Public domain in the US · 1945', licence: 'Public domain in the US', source_url: 'https://archive.org/details/Detour' },
];
const FREE = { title: 'Free to watch now', text: 'Public-domain and openly licensed films from the Internet Archive. Each card says what its licence is.',
  source_url: 'https://archive.org/details/feature_films', films: FILMS };
const SETUP = { title: 'Watch something free, right now', text: 'Public-domain and openly licensed films from the Internet Archive, with no download client and no VPN. Press Play: the film is fetched, then it starts.',
  actions: [{ label: 'Play Big Buck Bunny', href: `#/title/movie/${BBB}` }] };
const TITLE = { id: BBB, kind: 'movie', title: 'Big Buck Bunny', year: '2008', description: 'A rabbit and three bullies.', poster: null, backdrop: null,
  genres: ['Animation'], cast: [], directors: [], runtime: '10 min' };
const OFFER = { id: BBB, title: 'Big Buck Bunny', year: '2008', minutes: 10, size: 61878609, licence: 'CC BY 3.0 · © Blender Foundation',
  licence_url: 'https://creativecommons.org/licenses/by/3.0/', source_url: FILMS[0].source_url, state: 'available', pct: 0 };
const COPY = { media: { id: 7, title: 'Big Buck Bunny (2008).mp4', rel_path: 'Big Buck Bunny (2008).mp4', kind: 'video', size: 61878609, browser_playable: true, mime: 'video/mp4' },
  season: null, episodes: [], position: 0, duration: 0, added_by: null };
const AVAIL = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1', free: OFFER };

test('F1. Home on a fresh install shows the hero in words and the free shelf with licences, no page error', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true,
    answers: { '/api/entertainment/recommendations': { hero: null, setup: SETUP, free: FREE, for_you: [], explore: [] } } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('.free-shelf .card').length === 2, { what: 'the free shelf' });
    const page = await b.evaluate(() => ({
      hero: document.querySelector('.hero.is-setup')?.textContent ?? '',
      shelf: document.querySelector('.free-shelf')?.textContent ?? '',
      note: document.querySelector('.free-note a')?.href ?? null,
      words: document.querySelector('.free-note')?.textContent ?? '',
    }));
    assert.match(page.hero, /Watch something free, right now/);
    assert.match(page.hero, /no download client and no VPN/, 'the hero says what plays, in words');
    assert.match(page.shelf, /CC BY 3\.0 · © Blender Foundation/, 'the card says its licence and the credit it requires');
    assert.match(page.shelf, /Public domain/);
    assert.equal(page.note, 'https://archive.org/details/feature_films', 'and where the films come from');
    assert.equal(page.words, FREE.text, 'the line reads as the server wrote it, with the archive named once');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('F1b. a free film that is ready says so once: the ribbon, and no library check over it', { skip }, async () => {
  const films = [{ ...FILMS[0], state: 'ready' }, FILMS[1]];
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/entertainment/recommendations': { hero: null, setup: SETUP, free: { ...FREE, films }, for_you: [], explore: [] },
    '/api/library?page_size=100': { items: FILMS.map((f, i) => ({ title: { id: f.id, kind: 'movie', title: f.title, year: f.year }, files: [{ id: 7 + i }] })), total: 2, page: 1 } } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.free-shelf .is-owned'), { what: 'the check on the other film' });
    const badges = await b.evaluate(() => [...document.querySelectorAll('.free-shelf .card')].map((c) => [...c.querySelectorAll('.poster-badge')].map((x) => x.textContent || 'check').join('+')).join(', '));
    assert.equal(badges, 'Ready to play, Free+check');
    const spoken = await b.evaluate(() => [...document.querySelectorAll('.free-shelf .card')].map((c) => c.getAttribute('aria-label')).join(' | '));
    assert.equal(spoken, 'Big Buck Bunny, 2008, in your library | Detour, 1945, in your library', 'a screen reader hears it on both');
  } finally {
    await b.close();
  }
});

// F1b's flake (12-27, load ~18): the free shelf comes from a lazy free.js, and the library's checks went on the cards
// Home had when its library answer came. A free.js later than that left the shelf with no check, for good.
test('F1c. a free shelf that lands after the library check still gets its checks', { skip }, async () => {
  let release;
  const freeGate = new Promise((r) => { release = r; });
  const library = { items: FILMS.map((f, i) => ({ title: { id: f.id, kind: 'movie', title: f.title, year: f.year }, files: [{ id: 7 + i }] })), total: 2, page: 1 };
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/entertainment/recommendations': { hero: null, setup: SETUP, free: FREE, for_you: [], explore: [] },
    '/api/library?page_size=24': library,
    '/api/library?page_size=100': library,
    // free.js only once the library row is on Home (readyToWatch has marked the cards it had): a loaded host's order.
    '/static/free.js': () => freeGate.then(() => text(fs.readFileSync(path.join(__dirname, '../app/static/free.js')), 'text/javascript')),
  } });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.shelf-ready'), { what: 'the library row (its checks went on)' });
    assert.equal(await b.evaluate(() => document.querySelectorAll('.free-shelf').length), 0, 'free.js is still held');
    release();
    await b.waitFor(() => document.querySelectorAll('.free-shelf .card').length === 2, { what: 'the late free shelf' });
    await b.waitFor(() => document.querySelectorAll('.free-shelf .is-owned').length === 2, { what: 'both checks on the late shelf', timeout: 5000 });
    const spoken = await b.evaluate(() => [...document.querySelectorAll('.free-shelf .card')].map((c) => c.getAttribute('aria-label')).join(' | '));
    assert.equal(spoken, 'Big Buck Bunny, 2008, in your library | Detour, 1945, in your library');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('F2. a free film\'s sheet says what it is, and Play fetches it over HTTPS then plays the library copy', { skip }, async () => {
  let fetched = false;
  let sawFetch;
  const fetchSeen = new Promise((r) => { sawFetch = r; });
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    [`/api/entertainment/title/movie/${BBB}`]: TITLE,
    [`/api/entertainment/availability/movie/${BBB}`]: () => ({ ...AVAIL, local: fetched ? [COPY] : [] }),
    [`/api/entertainment/availability/movie/${BBB}?library=true`]: () => ({ ...AVAIL, free: undefined, local: fetched ? [COPY] : [], partial: true }),
    [`/api/free/${BBB}/fetch`]: () => { fetched = true; sawFetch(); return { ...OFFER, state: 'ready', pct: 100 }; },
    [`/api/free/${BBB}`]: () => ({ ...OFFER, state: fetched ? 'ready' : 'available' }),
  } });
  try {
    await b.open(`#/title/movie/${BBB}`);
    await b.waitFor(() => /Free to watch/.test(document.querySelector('#title-dialog[open] .play-hint')?.textContent ?? ''), { what: 'the free line' });
    const hint = await b.evaluate(() => document.querySelector('#title-dialog .play-hint').textContent);
    assert.match(hint, /Free to watch: CC BY 3\.0 · © Blender Foundation, from the Internet Archive\./);
    assert.match(hint, /about 59 MB/);
    const chooser = await b.evaluate(() => [...document.querySelectorAll('#title-dialog button')].some((x) => /Choose a version|Other versions/.test(x.textContent)));
    assert.equal(chooser, false, 'no other version is offered beside the free copy');
    await b.click('#title-dialog .btn-primary');
    // The mocked fetch answer settles this; the deadline is a 10 s backstop, never a sleep.
    await Promise.race([fetchSeen, new Promise((r) => setTimeout(r, 10000).unref())]);
    assert.equal(fetched, true, 'Play asked the server to fetch the film');
    const asked = b.requests.map((r) => `${r.method} ${r.path}`);
    assert.ok(asked.includes(`POST /api/free/${BBB}/fetch`), asked.join(', '));
    assert.ok(!asked.some((a) => /\/api\/torrents|\/api\/downloads/.test(a)), 'no torrent was asked for');
    assert.deepEqual((await b.errors()).filter((e) => !/play\(\)|NotSupported|NotAllowed|media/i.test(e)), []);
  } finally {
    await b.close();
  }
});

test('F2b. a quick answer\'s free copy is not fetched when the full answer is not there (round 3)', { skip }, async () => {
  // The quick library-only answer can't see a download of this title; before round 3 it still carried `free`, so Play
  // skipped the real answer and fetched a second copy beside the download. The full answer here fails, as it does
  // when the downloads' answer is slow: Play must ask again and stop, never fetch on the quick answer's word.
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    [`/api/entertainment/title/movie/${BBB}`]: TITLE,
    [`/api/entertainment/availability/movie/${BBB}`]: reply(503, { detail: 'busy' }),
    [`/api/entertainment/availability/movie/${BBB}?library=true`]: { ...AVAIL, partial: true },
    [`/api/free/${BBB}/fetch`]: { ...OFFER, state: 'ready', pct: 100 },
    [`/api/free/${BBB}`]: OFFER,
  } });
  try {
    await b.open(`#/title/movie/${BBB}`);
    await b.waitFor(() => /Free to watch/.test(document.querySelector('#title-dialog[open] .play-hint')?.textContent ?? ''), { what: 'the quick answer' });
    // Both of the sheet's own questions are answered (the quick one, then the failing full one) before Play is pressed.
    await b.waitFor(() => performance.getEntriesByType('resource').filter((e) => e.name.includes('/availability/')).length >= 2, { what: 'both answers' });
    await b.click('#title-dialog .btn-primary');
    await b.waitFor(() => /check your library/.test(document.body.textContent), { timeout: 8000, what: 'Play to say it could not check' });
    const asked = b.requests.map((r) => `${r.method} ${r.path}`);
    assert.ok(!asked.includes(`POST /api/free/${BBB}/fetch`), `no free fetch on a quick answer: ${asked.join(', ')}`);
  } finally {
    await b.close();
  }
});

test('F3. the hero\'s "Not interested" shows a focus ring for the keyboard', { skip }, async () => {
  const hero = { id: 'tt1375666', kind: 'movie', title: 'Inception', year: '2010', description: 'Dreams.', poster: null, backdrop: null, genres: ['Sci-Fi'], cast: [], directors: [], runtime: '148 min' };
  const b = await launch({ viewport: { width: 1280, height: 800 }, answers: {
    '/api/entertainment/recommendations': { hero, for_you: [], explore: [] } } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.hero-dismiss'), { what: 'the hero' });
    for (let i = 0; i < 12; i++) {
      const at = await b.focused();
      if (at.name === 'Not interested') break;
      await b.key('Tab');
    }
    const look = await b.evaluate(() => {
      const el = document.querySelector('.hero-dismiss');
      const css = getComputedStyle(el);
      return { focused: document.activeElement === el, visible: el.matches(':focus-visible'), style: css.outlineStyle, width: parseFloat(css.outlineWidth) };
    });
    assert.equal(look.focused, true, 'the keyboard reaches it');
    assert.ok(look.visible && look.style === 'solid' && look.width >= 2, `a visible ring (base.css's :focus-visible, which the quiet button keeps): ${JSON.stringify(look)}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
