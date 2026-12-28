'use strict';
// docs/NEWCOMER-TEST.md, findings 3, 4 and 7, in a real browser (headless Chrome, tests/sheet_browser.js): a new install
// without a VPN never shows a Get & play that can only be refused. The server's `no_vpn` (tests/test_d32_free_films.py)
// is what tells the sheet; an install with a VPN has no such key, and N4 and N6 hold that its sheet is as it was.
// N1  A film that isn't free: what is missing, then the free films (Home), and the VPN's setup for the administrator.
// N2  A member is told whom to ask; without free films there is no button at all.
// N3  A tap on the waiting button is not turned into a trip to Home.
// N4  With a VPN (no `no_vpn`): Get & play, as before.
// N5  A show: no Get & play on any row, no "missing episodes" to get.
// N6  The same show with a VPN: the rows' buttons, as before.
// N7  The player: a drive that isn't there is not "busy".
// N8  Set-up shows the name the person will sign in with, and sends the same request as before.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/newcomer_no_vpn_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const opts = { skip, timeout: 60000 };
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true };
const STATUS = { version: 'test', qbittorrent: 'down', vpn_off: true, no_vpn: true, storage: [], min_free_bytes: 0,
  index: { running: false, items: 0 }, sources: { checked: 0, failing: [] }, legal_notice: '' };
const FILM = { id: 'tt1375666', kind: 'movie', title: 'Inception', year: '2010', description: 'Dreams.', poster: null, backdrop: null,
  rating: '', runtime: '148 min', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false, trailer: null, episodes: [], disambiguator: null };
const NOTHING = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const OFF = 'Downloads are off until a VPN is set up';
const FOR_ADMIN = { words: OFF, admin: true, free: true };
const FOR_MEMBER = { words: `${OFF}. Ask whoever runs Static here; your files still play.`, admin: false, free: true };
const SHOW = { ...FILM, id: 'tt0903747', kind: 'series', title: 'Breaking Bad', year: '2008',
  episodes: [1, 2, 3].map((episode) => ({ season: 1, episode, title: `E${episode}`, released: '2008-01-20T00:00:00Z', overview: '', still: null })) };
const SHOW_ANSWER = { ...NOTHING, episodes: [1, 2, 3].map((episode) => ({ season: 1, episode, status: 'missing', owned: false })),
  summary: { total: 3, available: 0, missing: 3, downloading: 0, upcoming: 0, by_season: {} } };

const film = (more, extra = {}) => ({
  [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
  [`/api/entertainment/availability/movie/${FILM.id}`]: { ...NOTHING, ...more },
  [`/api/entertainment/availability/movie/${FILM.id}?library=true`]: { ...NOTHING, ...more, partial: true },
  ...extra,
});
const show = (more, extra = {}) => ({
  [`/api/entertainment/title/series/${SHOW.id}`]: SHOW,
  [`/api/entertainment/availability/series/${SHOW.id}`]: { ...SHOW_ANSWER, ...more },
  [`/api/entertainment/availability/series/${SHOW.id}?library=true`]: { ...SHOW_ANSWER, ...more, partial: true },
  ...extra,
});
const hinted = () => /isn’t in your library/.test(document.querySelector('#title-dialog[open] .play-hint:not([hidden])')?.textContent ?? '');
// Every button's words on the open sheet that a person can see.
const sheet = () => {
  const seen = (el) => el.offsetParent && !el.closest('[hidden]');
  return { hint: document.querySelector('#title-dialog[open] .play-hint')?.textContent ?? '',
    buttons: [...document.querySelectorAll('#title-dialog[open] button')].filter(seen).map((x) => x.textContent.trim()).filter(Boolean),
    wide: document.documentElement.scrollWidth <= innerWidth };
};
const NEVER = /Get & play|Get \d+|Get episodes|Auto-get|Choose a version|Other versions|Find another copy/;

test('N1. no VPN: the sheet says what is missing, offers the free films and the VPN\'s setup', opts, async () => {
  const b = await launch({ ...PHONE, answers: film({ no_vpn: FOR_ADMIN }, { '/api/auth/session': ADMIN, '/api/system/status': STATUS }) });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(hinted, { what: 'what is missing' });
    const at = await b.evaluate(sheet);
    assert.equal(at.hint, `This film isn’t in your library. ${OFF}.`);
    assert.ok(at.buttons.includes('Watch a free film') && at.buttons.includes('Set up the VPN'), at.buttons.join(' | '));
    assert.ok(!at.buttons.some((x) => NEVER.test(x)), `nothing that can only be refused: ${at.buttons.join(' | ')}`);
    assert.ok(at.wide, 'no sideways scroll on a phone');
    // The dialog's close event comes a moment after it closes, and takes a title out of the address: a person can't be
    // that quick, this test can. So it goes on only after the event.
    await b.evaluate(() => { document.querySelector('#title-dialog').addEventListener('close', () => { window.sheetClosed = true; }, { once: true }); });
    await b.click('#title-dialog [data-primary="free"]');
    await b.waitFor(() => window.sheetClosed && !document.querySelector('#title-dialog[open]') && ['#/', '#/home', ''].includes(location.hash), { what: 'Home, the sheet closed' });
    // Only the hash changes: b.open would wait for a page load that never comes.
    await b.evaluate((hash) => { location.hash = hash; }, `#/title/movie/${FILM.id}`);
    await b.waitFor(hinted, { what: 'the sheet again' });
    await b.click('#title-dialog [data-primary="vpn"]');
    await b.waitFor(() => !document.querySelector('#title-dialog[open]') && location.hash.startsWith('#/system'), { what: 'Settings' });
    assert.ok(!b.requests.some((r) => r.method === 'POST' && /torrents|downloads|releases/.test(r.path)), 'no download was asked for');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('N2. no VPN, a member: whom to ask; without free films no button at all', opts, async () => {
  for (const free of [true, false]) {
    const b = await launch({ ...PHONE, answers: film({ no_vpn: { ...FOR_MEMBER, free } }, { '/api/system/status': STATUS }) });
    try {
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor(hinted, { what: 'what is missing' });
      const at = await b.evaluate(sheet);
      assert.equal(at.hint, `This film isn’t in your library. ${OFF}. Ask whoever runs Static here; your files still play.`);
      assert.equal(at.buttons.includes('Watch a free film'), free, at.buttons.join(' | '));
      assert.ok(!at.buttons.includes('Set up the VPN'), 'not a member\'s to set up');
      assert.ok(!at.buttons.some((x) => NEVER.test(x)), at.buttons.join(' | '));
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  }
});

test('N3. a tap on the waiting button waits for the answer, and is not a trip to Home', opts, async () => {
  let answer;
  const held = new Promise((r) => { answer = r; });
  const slow = () => held.then(() => ({ ...NOTHING, no_vpn: FOR_MEMBER }));
  const b = await launch({ ...PHONE, answers: film({}, { '/api/system/status': STATUS,
    [`/api/entertainment/availability/movie/${FILM.id}`]: slow, [`/api/entertainment/availability/movie/${FILM.id}?library=true`]: slow }) });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog[open] .btn-primary.is-pending')?.textContent.trim() === 'Play', { what: 'the waiting button, which never says Get & play here' });
    await b.click('#title-dialog .btn-primary.is-pending');
    answer();
    await b.waitFor(hinted, { what: 'the answer' });
    await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    assert.ok(await b.evaluate(() => !!document.querySelector('#title-dialog[open]')), 'the sheet stays, with its sentence');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('N3b. a VPN that was set up and isn\'t there just now takes nothing away', opts, async () => {
  let answer;
  const held = new Promise((r) => { answer = r; });
  const slow = () => held.then(() => NOTHING);
  const b = await launch({ ...PHONE, answers: film({}, { '/api/system/status': { ...STATUS, no_vpn: false, downloads_stopped: OFF },
    [`/api/entertainment/availability/movie/${FILM.id}`]: slow, [`/api/entertainment/availability/movie/${FILM.id}?library=true`]: slow }) });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    // The header's words are set in the same step as what the button may say, so the button is judged after it.
    await b.waitFor((off) => document.querySelector('#server-label')?.textContent === off && !!document.querySelector('#title-dialog[open] .btn-primary.is-pending'), { what: 'the status answer and the waiting button' }, OFF);
    assert.equal(await b.evaluate(() => document.querySelector('#title-dialog[open] .btn-primary.is-pending').textContent.trim()), 'Get & play');
    answer();
    await b.waitFor(() => /Get & play/.test(document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent ?? ''), { what: 'Get & play' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('N4. with a VPN the same film offers Get & play, as before', opts, async () => {
  const b = await launch({ ...PHONE, answers: film({}, { '/api/auth/session': ADMIN }) });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => /Get & play/.test(document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent ?? ''), { what: 'Get & play' });
    const at = await b.evaluate(sheet);
    assert.ok(at.buttons.some((x) => /Choose a version/.test(x)), at.buttons.join(' | '));
    assert.ok(!at.buttons.some((x) => /free film|Set up the VPN/.test(x)), at.buttons.join(' | '));
    assert.ok(!/VPN/.test(at.hint), at.hint);
  } finally {
    await b.close();
  }
});

test('N5. no VPN, a show: no row and no season offers what can only be refused', opts, async () => {
  const b = await launch({ ...PHONE, answers: show({ no_vpn: FOR_ADMIN }, { '/api/auth/session': ADMIN, '/api/system/status': STATUS }) });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(hinted, { what: 'what is missing' });
    await b.waitFor(() => (document.querySelector('#title-dialog[open]').textContent.match(/Not in your library/g) ?? []).length === 3, { what: 'three rows in words' });
    const at = await b.evaluate(sheet);
    assert.equal(at.hint, `This episode isn’t in your library. ${OFF}.`);
    assert.ok(!at.buttons.some((x) => NEVER.test(x)), at.buttons.join(' | '));
    assert.ok(at.buttons.includes('Watch a free film'), at.buttons.join(' | '));
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('N6. with a VPN the show\'s rows and seasons are as before', opts, async () => {
  const b = await launch({ ...PHONE, answers: show({}, { '/api/auth/session': ADMIN }) });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(() => [...document.querySelectorAll('#title-dialog[open] button')].filter((x) => /Get & play/.test(x.textContent)).length >= 4, { what: 'the main button and three rows' });
    const at = await b.evaluate(sheet);
    assert.ok(at.buttons.includes('Get episodes') && at.buttons.includes('Auto-get'), at.buttons.join(' | '));
    assert.ok(!/Not in your library/.test(await b.evaluate(() => document.querySelector('#title-dialog[open]').textContent)));
  } finally {
    await b.close();
  }
});

test('N7. a drive that is gone is named; a busy server still says busy', opts, async () => {
  const media = { id: 7, title: 'Film.mp4', rel_path: 'Film.mp4', kind: 'video', size: 1e6, browser_playable: true, mime: 'video/mp4' };
  const local = [{ media, season: null, episodes: [], position: 0, duration: 0, added_by: null }];
  for (const [detail, title, words] of [['Your library drive isn’t answering. Try again soon.', 'Your library drive isn’t answering', /Check that its drive is connected/],
    ['Busy', 'Your library is busy', /Try again in a moment/]]) {
    const b = await launch({ ...PHONE, answers: film({ local }, { '/api/media/7/playback-info': reply(503, { detail }) }) });
    try {
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor(() => document.querySelector('#title-dialog[open] .btn-primary:not(.is-pending)')?.textContent.trim() === 'Play', { what: 'Play' });
      await b.click('#title-dialog .btn-primary');
      await b.waitFor((t) => document.querySelector('#player-dialog[open]')?.textContent.includes(t), { what: title, timeout: 15000 }, title);
      assert.match(await b.evaluate(() => document.querySelector('#player-dialog').textContent), words);
    } finally {
      await b.close();
    }
  }
});

test('N8. set-up shows the name to sign in with, and asks for the token by its file\'s name', opts, async () => {
  const sent = [];
  const b = await launch({ ...PHONE, answers: {
    '/api/auth/session': { authenticated: false, setup_required: true, setup_user: 'boss' },
    '/api/auth/setup': (req) => { sent.push(req.body); return reply(403, { detail: 'That isn’t this server’s set-up token. Copy all of it from the file bootstrap-token and try again.' }); },
  } });
  try {
    await b.open('#/');
    await b.waitFor(() => document.querySelector('#setup-user')?.offsetParent, { what: 'the set-up form' });
    assert.deepEqual(await b.evaluate(() => { const u = document.querySelector('#setup-user'); return [u.value, u.readOnly, u.autocomplete, u.labels[0].textContent.trim()]; }),
      ['boss', true, 'username', 'Your user name']);
    // A stranger typed their own name into it, and it landed in the password box: it must not look like a box.
    assert.deepEqual(await b.evaluate(() => { const c = getComputedStyle(document.querySelector('#setup-user')); return [c.borderTopWidth, c.backgroundColor, c.backgroundImage]; }),
      ['0px', 'rgba(0, 0, 0, 0)', 'none']);
    const submit = () => document.querySelector('#setup-user').form.requestSubmit();
    await b.evaluate(submit);
    await b.waitFor(() => /set-up token from the file bootstrap-token/.test(document.querySelector('#setup-error').textContent), { what: 'the missing token' });
    await b.evaluate(() => { for (const [id, v] of [['token', 'abc'], ['pass', 'movienight1234'], ['pass2', 'movienight1234']]) document.querySelector(`#setup-${id}`).value = v; });
    await b.evaluate(submit);
    await b.waitFor(() => /isn’t this server’s set-up token/.test(document.querySelector('#setup-error').textContent), { what: 'the server\'s own sentence' });
    assert.equal(sent.length, 1);
    assert.deepEqual(Object.keys(sent[0]).sort(), ['bootstrap_token', 'password'], 'the request is as before: the name is only shown');
  } finally {
    await b.close();
  }
});
