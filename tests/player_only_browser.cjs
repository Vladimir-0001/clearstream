'use strict';
// docs/APP-STORE-LISTING.md "The store app", in a real browser (headless Chrome, tests/sheet_browser.js): the page the
// App Store app gets (app/playeronly.py `page`) never offers to get anything, and never asks the server for what it
// refuses. The page and the refusals are made here from playeronly.py's own rules; test_d48_player_only.py holds the server.
// P1  A film that isn't here: that it isn't, and nothing to tap that would get it.
// P2  A show, one episode here and two not: Play and the words "Not in your library", no Auto-get, no Get episodes.
// P3  A film that's here plays; the sheet has no second copy to look for.
// P4  Home, Movies, Library, Settings and People, for the administrator: no such word, no request that is refused.
// P5  The public demo has the TV Shows tab too, and a film it can't show any more today says so in the server's words.
// P9  Settings → Devices on the public demo: Connect your phone in a browser and no card in the app; the list, which the
//     demo's server refuses, isn't asked for. On your own server the app still has Link a TV and the list.
// P6  The same film in the ordinary page offers Get & play: the tests above look at the right thing.
// P7  The public demo's sign-in page: "Look around" opens Home with no password; the store app's own page hasn't got it.
// P8  Coming from the website (/?look) there is nothing to tap, once; without the demo it does nothing.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/player_only_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const opts = { skip: !chrome() && 'no Chrome or Chromium', timeout: 90000 };
const APP = path.join(__dirname, '..', 'app');
const RULES = fs.readFileSync(path.join(APP, 'playeronly.py'), 'utf8');
// playeronly.py's own regular expressions and names, so this test can't drift from them.
const rule = (name) => new RegExp(`^(?:${[...RULES.split(`${name} = re.compile(`)[1].split('\n)')[0].matchAll(/^ {4}r"(.*?)"/gm)].map((m) => m[1]).join('')})$`);
const READS_REFUSED = rule('READS_REFUSED'), WRITES = rule('WRITES');
const MODULES = [...RULES.split('MODULES = ')[1].split('))')[0].matchAll(/"([a-z-]+)"/g)].map((m) => `/static/${m[1]}.js`);
const refused = ({ method, path: p }) => (p.startsWith('/api/') ? (method === 'GET' ? READS_REFUSED.test(p) : !WRITES.test(`${method} ${p}`)) : MODULES.includes(p));

const INDEX = fs.readFileSync(path.join(APP, 'static', 'index.html'), 'utf8');
const page = (demo) => {
  let html = INDEX.replace(/<!--get-->[^]*?<!--\/get-->/g, '').replace('<html ', '<html data-player-only="" ');
  if (demo) html = html.replace('<html ', '<html data-demo="" ');
  else html = html.replace(/<!--demo-->[^]*?<!--\/demo-->/g, '');
  return html.replace(/<!--\/?(?:get|demo)-->/g, '');
};

const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };
const STATUS = { version: 'test', qbittorrent: 'ok', no_vpn: true, storage: [], min_free_bytes: 0,
  index: { running: false, items: 0 }, sources: { checked: 0, failing: [] }, legal_notice: 'Static plays the files you add.' };
const FILM = { id: 'tt1375666', kind: 'movie', title: 'Inception', year: '2010', description: 'Dreams.', poster: null, backdrop: null,
  rating: '', runtime: '148 min', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false, trailer: null, episodes: [], disambiguator: null };
const SHOW = { ...FILM, id: 'tt0903747', kind: 'series', title: 'Breaking Bad', year: '2008',
  episodes: [1, 2, 3].map((episode) => ({ season: 1, episode, title: `E${episode}`, released: '2008-01-20T00:00:00Z', overview: '', still: null })) };
const NOT_HERE = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  no_vpn: { words: 'Not in your library.', admin: false, free: false } };
const file = (id, name, extra = {}) => ({ media: { id, title: name, rel_path: name, kind: 'video', size: 1e6, browser_playable: true, mime: 'video/mp4' },
  season: null, episodes: [], position: 0, duration: 0, added_by: null, ...extra });
const SHOW_ANSWER = { ...NOT_HERE, local: [file(9, 'Breaking.Bad.S01E01.mp4', { season: 1, episodes: [1] })],
  episodes: [1, 2, 3].map((episode) => ({ season: 1, episode, status: episode === 1 ? 'ready' : 'missing', state: episode === 1 ? 'ready' : 'missing', owned: episode === 1, media_id: episode === 1 ? 9 : null })),
  summary: { ready: 1, missing: 2, downloading: 0, upcoming: 0, unknown: 0, total: 3, specials_ready: 0, seasons: 1, complete: false } };
const ACCOUNT = { username: 'sbx-member', role: 'member', disabled: false, created_at: 1, last_seen_at: 1, sessions: 1, in_progress: 2, finished: 3,
  watched_seconds: 7200, watchlist: 4, downloads: { count: 0, size: 0 } };

const title = (item, kind, answer) => ({
  [`/api/entertainment/title/${kind}/${item.id}`]: item,
  [`/api/entertainment/availability/${kind}/${item.id}`]: answer,
  [`/api/entertainment/availability/${kind}/${item.id}?library=true`]: { ...answer, partial: true },
});
const store = (answers = {}, demo = false) => launch({ ...PHONE, answers: {
  '/': text(page(demo), 'text/html'),
  ...Object.fromEntries(MODULES.map((m) => [m, reply(404, { detail: 'not here' })])),
  '/api/auth/session': ADMIN, '/api/system/status': STATUS, '/api/admin/accounts': { accounts: [ACCOUNT], errors: [], unattributed_downloads: 0 },
  '/api/admin/activity': [], '/api/entertainment/recommendations': { hero: null, for_you: [], explore: [] }, ...answers } });

const NEVER = /Get & play|Get \d|Get episodes|Get missing|Auto-get|Choose a version|Other versions|Find another copy|download|torrent|magnet|indexer|\bVPN\b|Sources|\bnull\b|undefined/i;
// Every word on the page a person can see or a screen reader reads, and every button's label.
const words = () => {
  const out = [];
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const el = walk.currentNode.parentElement;
    if (!/^(SCRIPT|STYLE|TEMPLATE)$/.test(el.tagName) && el.checkVisibility()) out.push(walk.currentNode.nodeValue.trim());
  }
  for (const el of document.querySelectorAll('[aria-label], [title], [placeholder]'))
    if (el.checkVisibility()) out.push(el.getAttribute('aria-label') ?? '', el.title, el.getAttribute('placeholder') ?? '');
  return out.filter(Boolean);
};
const clean = async (b, where) => {
  assert.deepEqual((await b.evaluate(words)).filter((w) => NEVER.test(w)), [], `${where}: nothing about getting anything`);
  assert.deepEqual(b.requests.filter(refused).map((r) => `${r.method} ${r.path}`), [], `${where}: nothing asked for that is refused`);
  assert.deepEqual(await b.errors(), [], `${where}: no error`);
};
const hint = () => document.querySelector('#title-dialog[open] .play-hint:not([hidden])')?.textContent ?? '';
const primary = () => document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent.trim();

test('P1. a film that isn\'t here: the sheet says so, and offers nothing', opts, async () => {
  const b = await store(title(FILM, 'movie', NOT_HERE));
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => /isn’t in your library/.test(document.querySelector('#title-dialog[open] .play-hint:not([hidden])')?.textContent ?? ''), { what: 'the sentence' });
    assert.equal(await b.evaluate(hint), 'This film isn’t in your library.');
    await clean(b, 'the film');
  } finally {
    await b.close();
  }
});

test('P2. a show: what is here plays, what isn\'t is said in words', opts, async () => {
  const b = await store(title(SHOW, 'series', SHOW_ANSWER));
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(() => [...document.querySelectorAll('#title-dialog[open] .episode-state')].filter(e => e.textContent.trim() === 'Not in your library').length === 2, { what: 'two rows in words' });
    await b.waitFor(() => /^Play/.test(document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent.trim() ?? ''), { what: 'Play' });
    await clean(b, 'the show');
  } finally {
    await b.close();
  }
});

test('P3. a film that is here: Play, and no other copy', opts, async () => {
  const b = await store(title(FILM, 'movie', { ...NOT_HERE, no_vpn: undefined, local: [file(7, 'Inception (2010).mp4')] }));
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent.trim() === 'Play', { what: 'Play' });
    assert.equal(await b.evaluate(primary), 'Play');
    await clean(b, 'the film');
  } finally {
    await b.close();
  }
});

// What app/routers/library.py answers the store app when nothing is there.
const EMPTY = 'Nothing in your library yet. Add films on your server, and they show up here.';
const EMPTY_LIBRARY = { items: [], total: 0, page: 1, page_size: 24, errors: [], downloads_available: true,
  stats: { contributors: [], movies: 0, series: 0, episodes: 0, missing: 0, files: 0, size: 0, empty: EMPTY } };

test('P4. every page the administrator can reach', opts, async () => {
  const b = await store({ '/api/library': EMPTY_LIBRARY });
  try {
    await b.open('#/');
    await b.waitFor(() => document.querySelector('.view.is-active, .view:not([hidden])'), { what: 'Home' });
    for (const [hash, view] of [['#/home', 'home'], ['#/movies', 'browse'], ['#/library', 'library'], ['#/watchlist', 'watchlist'], ['#/system', 'system'], ['#/accounts', 'accounts'],
      ['#/downloads', 'home'], ['#/connections', 'home']]) { // the last two aren't pages here
      await b.evaluate((to) => { location.hash = to; }, hash);
      await b.waitFor((id) => document.querySelector(`#view-${id}`)?.offsetParent, { what: `${hash} -> ${view}` }, view);
      if (view === 'library') {
        await b.waitFor((says) => document.querySelector('#library-grid')?.textContent.includes(says), { what: 'the empty library' }, EMPTY);
        assert.equal(await b.evaluate(() => document.querySelectorAll('#library-grid a, #library-grid button').length), 0, 'nothing to find a show with');
      }
      if (view === 'system') await b.waitFor(() => /open it in a web browser/.test(document.querySelector('#view-system').textContent), { what: 'the settings' });
      if (view === 'accounts') await b.waitFor(() => document.querySelector('#accounts-list .account:not(.is-skeleton)'), { what: 'the people' });
      await clean(b, hash);
    }
  } finally {
    await b.close();
  }
});

test('P5. the public demo: TV Shows is there, and a film refused for today says when to come back', opts, async () => {
  const RESTING = 'The demo has shown all the film it can for today. Please come back tomorrow.';
  const film = title(FILM, 'movie', { ...NOT_HERE, no_vpn: undefined, local: [file(7, 'Inception (2010).mp4')] });
  const b = await store({ ...film, '/api/media/7/playback-info': reply(429, { detail: RESTING }) }, true);
  try {
    await b.open('#/series');
    await b.waitFor(() => document.querySelector('#view-browse')?.offsetParent, { what: 'TV Shows' });
    assert.equal(await b.evaluate(() => document.querySelector('.tabbar [aria-current="page"]')?.textContent.trim()), 'TV Shows');
    // open() waits for a page load, and a new hash on the same page is none.
    await b.evaluate((id) => { location.hash = `#/title/movie/${id}`; }, FILM.id);
    await b.waitFor(() => document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent.trim() === 'Play', { what: 'Play' });
    await b.evaluate(() => document.querySelector('#title-dialog[open] .btn-primary').click());
    await b.waitFor(() => /come back tomorrow/.test(document.querySelector('#player-dialog[open]')?.textContent ?? ''), { what: 'the server\'s words' });
    const seen = await b.evaluate(words);
    assert.ok(seen.includes('Not right now') && !seen.some((w) => /library is busy|Try again/.test(w)), JSON.stringify(seen));
  } finally {
    await b.close();
  }
});

test('P9. Settings on the public demo has no Devices list to be refused', opts, async () => {
  const DEVICES = '/api/auth/devices';
  const LIST = [{ id: 1, client: 'Static on iPhone', kind: 'browser', current: true, created_at: 1, last_seen_at: 1 }];
  const card = async (demo, inApp) => {
    const b = await store({ [DEVICES]: demo ? reply(403, { detail: 'not on the demo' }) : LIST }, demo);
    try {
      await b.open('#/');
      await b.evaluate((app) => { if (app) window.ReactNativeWebView = { postMessage() {} }; location.hash = '#/system'; }, inApp);
      await b.waitFor(() => /open it in a web browser/.test(document.querySelector('#view-system').textContent), { what: 'the settings' });
      if (!demo) await b.waitFor(() => document.querySelector('#view-system .device-row'), { what: 'the list' });
      const seen = await b.evaluate(words);
      assert.ok(!seen.some((w) => /unavailable right now/.test(w)), JSON.stringify(seen));
      return { asked: b.requests.some((r) => r.path === DEVICES), says: ['Devices', 'Link a TV', 'Connect your phone'].filter((w) => seen.includes(w)) };
    } finally {
      await b.close();
    }
  };
  assert.deepEqual(await card(true, true), { asked: false, says: [] });
  assert.deepEqual(await card(true, false), { asked: false, says: ['Devices', 'Connect your phone'] });
  assert.deepEqual(await card(false, true), { asked: true, says: ['Devices', 'Link a TV'] });
});

test('P6. the ordinary page, same film: Get & play is there', opts, async () => {
  const b = await launch({ ...PHONE, answers: { ...title(FILM, 'movie', { ...NOT_HERE, no_vpn: undefined }), '/api/auth/session': ADMIN } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => /Get & play/.test(document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent ?? ''), { what: 'Get & play' });
    assert.ok((await b.evaluate(words)).some((w) => NEVER.test(w)));
    assert.ok(b.requests.some(refused), 'and it asks for what the store page never does');
  } finally {
    await b.close();
  }
});

test('P7. the demo opens with one tap and no password', opts, async () => {
  const OUT = { authenticated: false, setup_required: false };
  const plain = await store({ '/api/auth/session': OUT });
  try {
    await plain.open('#/', () => document.querySelector('#login-form')?.offsetParent);
    assert.equal(await plain.evaluate(() => document.querySelectorAll('#login-demo').length), 0);
  } finally {
    await plain.close();
  }
  const b = await store({ '/api/auth/session': OUT, '/api/auth/demo': { ...ADMIN, username: 'demo', admin: false } }, true);
  try {
    await b.open('#/', () => document.querySelector('#login-demo')?.offsetParent);
    const [main, second] = await b.evaluate(() => ['#login-demo', '#login-form [type=submit]'].map((s) => getComputedStyle(document.querySelector(s)).backgroundColor));
    assert.notEqual(main, second, 'one main button');
    await b.evaluate(() => document.querySelector('#login-demo').click());
    await b.waitFor(() => document.querySelector('#view-home')?.offsetParent, { what: 'Home' });
    assert.equal(b.requests.filter((r) => r.method === 'POST' && r.path === '/api/auth/demo').length, 1);
    assert.equal(b.requests.filter((r) => r.path === '/api/auth/login').length, 0);
    await clean(b, 'the demo, looked around');
  } finally {
    await b.close();
  }
});

test('P8. the website leads into the demo with no tap at all, and anywhere else ?look is nothing', opts, async () => {
  const OUT = { authenticated: false, setup_required: false };
  const answers = { '/api/auth/session': OUT, '/api/auth/demo': { ...ADMIN, username: 'Guest 1234', admin: false } };
  const pressed = (b) => b.requests.filter((r) => r.path === '/api/auth/demo').length;
  const b = await store(answers, true);
  try {
    await b.open('?look', () => document.querySelector('#view-home')?.offsetParent);
    assert.equal(pressed(b), 1);
    assert.equal(await b.evaluate(() => location.search), '', 'a reload, or a link passed on, starts at the sign-in page');
    await clean(b, 'the demo, from the website');
  } finally {
    await b.close();
  }
  const plain = await store(answers);
  try {
    await plain.open('?look', () => document.querySelector('#login-form')?.offsetParent);
    assert.equal(pressed(plain), 0);
  } finally {
    await plain.close();
  }
});
