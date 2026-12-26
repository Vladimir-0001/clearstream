'use strict';
// Day 42 (README "Day 42: CC ✓ on the TV", docs/SUBTITLE-WARMUP.md on the subtitle-warm server branch, #792): the owner's
// tiny CC ✓ beside a warmed episode's words on the title page's episode rail (the show's episode rows). Round 2 (#796
// R1): only for the one file Play opens there (the row's `media_ids` exactly [that file's id]), only on this page's own
// fresh answer (none while a refresh is out, none after a failed one), only `subtitle_ready === true` with a known
// two-letter `subtitle_language`, and only while the viewer's kept pick for the show (the player's
// "audio:<user>:<show>:subs", under the library's raw name and the page's decoded one) is none or that language not
// forced. Continue watching carries no pill: an item says nothing of which file the answer is for, and the pill wrapped
// its line. H*: the app's own screens in tv_harness (no Chrome). C*: the real app (www/) in headless Chrome against a
// fake server (../../../tests/sheet_browser.js) at 1920x1080 and 1280x720, driven with the remote's keys.
// Run: node --test tests/ccpill42.test.js (C* skipped without Chrome). TV_WWW: another tree's www/ for C* (the code
// before this change, to see it fail there); for H*, run this file from that tree's tests/.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { launch, chrome } = require('../../../tests/sheet_browser.js');
const { tv, reply } = require('./tv_harness.js');

const WWW = path.resolve(process.env.TV_WWW || path.join(__dirname, '..', 'www'));
const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const USER = 'sbx-member';
const SESSION = { authenticated: true, setup_required: false, username: USER, csrf_token: 'x', admin: false };
const kept = (show) => `cs-tv:audio:${USER}:${show.toLowerCase()}:subs`;

// Continue watching: one show per case (the row keeps one card per show), each the next episode at 0:00 with the
// server's words. `fields` go on the item and its up_next, as the contract says. None shows the pill (round 2).
const CASES = [
  // [show, fields, the kept pick (undefined: none)]
  ['Alpha', { subtitle_ready: true, subtitle_language: 'en' }, undefined],
  ['Bravo', { subtitle_ready: true, subtitle_language: 'en' }, JSON.stringify({ language: 'en', forced: false })],
  ['Charlie', { subtitle_ready: true, subtitle_language: 'en' }, JSON.stringify({ language: 'es', forced: false })],
  ['Delta', { subtitle_ready: true, subtitle_language: 'en' }, 'off'],
  ['Echo', { subtitle_ready: true, subtitle_language: 'en' }, 'eng'], // an old plain-text pick: stale
  ['Foxtrot', { subtitle_ready: false, subtitle_language: 'en' }, undefined],
  ['Golf', { subtitle_ready: null }, undefined],
  ['Hotel', {}, undefined],
  ['India', { subtitle_ready: true }, undefined], // no language
  ['Juliet', { subtitle_ready: 'true', subtitle_language: 'en' }, undefined],
];
// Ordinary and long episode names (the desk's R1 probe): the words keep one line either way.
const NAMES = ['The Last Adventure', 'A New Beginning', 'Journey to the West', 'A Message from Home', 'A Long Way Home', 'The Empty House'];
function continueItem([show, fields], i) {
  const id = 9100 + i, name = NAMES[i % NAMES.length];
  const upNext = Object.assign({ season: 1, episode: 2, state: 'ready', released: '2024-01-01', episode_title: name,
    words: 'Next: S1 E2 · ' + name, status_words: '' }, fields);
  return Object.assign({ media: { id, title: `${show} S01E02`, kind: 'video', rel_path: `Shows/${show}/S01E02.mkv`, mtime: 1 },
    position: 0, duration: 2580, played_at: 1000 - i, // in this order, and long ago (no Pick up here)
    display: { title: show, subtitle: 'S1 · E2', kind: 'series', title_id: 'tt91000' + i }, up_next: upNext }, fields);
}
const homeAnswers = () => ({ '/api/auth/session': SESSION, '/api/playback': CASES.map(continueItem) });
const homeStorage = () => {
  const s = { 'cs-tv:who': JSON.stringify({ user: USER, at: Date.now() }) };
  for (const [show, , pick] of CASES) if (pick !== undefined) s[kept(show)] = pick;
  return s;
};

// H*: the title page's rail in tv_harness, with the R1 repros (the desk's probes): show "VIP", S2 E1 here as file 41.
const H_SHOW = { id: 'tt7000041', title: 'VIP', kind: 'series', year: '2024' };
const H_DURATION = 2700, H_KEY = 'cs-tv:audio:viewer:vip:subs';
const H_PATH = '/api/library/series/' + H_SHOW.id + '/episodes';
const hEp = () => ({ season: 2, episodes: [1], position: 0, duration: H_DURATION, played_at: 0, hidden: false,
  media: { id: 41, title: 'VIP S02E01', kind: 'video', size: 1, mtime: 1, rel_path: 'VIP (2024)/Season 02/VIP S02E01.mkv' } });
const hDisplay = { kind: 'series', title: 'VIP', title_id: H_SHOW.id, subtitle: 'S2 · E1 · Pilot', next: null };
// The server's answer for S2 E1: ready, in `fields`' language, for the files in `ids`.
const hVerdict = (fields = {}, ids = [41]) => ({ episodes: [Object.assign({ season: 2, episode: 1, status: 'ready', title: 'Pilot',
  media_ids: ids, released: '2024-01-01', subtitle_ready: true, subtitle_language: 'en' }, fields)] });
const hTracks = () => ({ '/api/media/41/display': hDisplay,
  '/api/media/41/subtitles': [{ id: 'e0', language: 'en', label: 'English', forced: false, auto: 'other' }],
  '/api/media/41/subtitles/e0.vtt': 'WEBVTT\n\n00:00:01.000 --> 00:00:15.000\nFirst' });
function hTv(answers, title = H_SHOW, name = 'VIP') {
  return tv({ library: [{ kind: 'series', name, year: '2024', title, files: [hEp()] }], answers,
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
    info: { duration: H_DURATION, mode: 'remux', language: 'en', audio: [{ language: 'es', default: true }] } });
}
async function hTitle(t, title) {
  const lib = t.H.lib.items[0];
  t.H.show('title', { entry: { title: title || lib.title, lib, name: lib.name, year: lib.year } });
  await t.flush(); await t.flush();
}
const hRail = (t) => t.H.screens.title.el.querySelector('.ep');
const hPill = (t) => !!hRail(t).querySelector('.cc');
// Play the rail's episode to `at` s, run `during` in the player, then Back to the title page.
async function hWatchThenBack(t, at, during) {
  hRail(t)._activate(); await t.flush();
  await t.answer(); await t.manifest(); await t.plays(at); await t.advance(1500);
  if (during) await during();
  await t.key('back');
  await t.flush(); await t.flush();
}

test('H1. the pill is the answer for the file Play opens: media_ids [99] or [41, 99] against file 41 show none', async () => {
  for (const [ids, want] of [[[41], true], [[99], false], [[41, 99], false], [[99, 41], false], [[], false], [undefined, false], [null, false]]) {
    const t = await hTv(Object.assign(hTracks(), { [H_PATH]: hVerdict({ media_ids: ids }) }));
    await hTitle(t);
    assert.equal(hPill(t), want, `media_ids ${JSON.stringify(ids)}`);
    hRail(t)._activate(); await t.flush();
    assert.equal(t.sessions[0].path, '/api/media/41/hls', 'Play still opens file 41');
  }
});

test('H2. a changed pick or a failed refresh takes the pill away at once; old answers never bring it back', async () => {
  // Back from the player while the refresh is answered 429: the page drew the pill before, none after.
  {
    const answers = Object.assign(hTracks(), { [H_PATH]: hVerdict() });
    const t = await hTv(answers);
    await hTitle(t);
    assert.ok(hPill(t), 'the fresh answer shows it');
    await hWatchThenBack(t, 315, async () => { answers[H_PATH] = () => reply(429, { detail: 'Too many requests' }); });
    assert.equal(t.screen(), 'title');
    assert.ok(!hPill(t), 'no pill after a 429 refresh');
    await t.advance(5000); await t.flush();
    assert.ok(!hPill(t), 'nor later');
  }
  // Off chosen in the player, then Back with the refresh still out: none, at once.
  {
    const answers = Object.assign(hTracks(), { [H_PATH]: hVerdict() });
    const t = await hTv(answers);
    await hTitle(t);
    assert.ok(hPill(t));
    await hWatchThenBack(t, 12, async () => {
      const el = t.H.screens.player.el;
      el.querySelectorAll('.osd-btn').find((b) => b.getAttribute('aria-label') === 'Subtitles')._activate();
      el.querySelectorAll('.menu-item')[0]._activate();
      await t.flush();
      assert.equal(t.storage.get(H_KEY), 'off', 'Off is kept');
      answers[H_PATH] = () => new Promise(() => {});
    });
    assert.equal(t.screen(), 'title');
    assert.ok(!hPill(t), 'no pill while the refresh is out, after Off');
  }
  // R2 finding 2 (the lead's repro): two refreshes for the same page overlap. A (Back once) is held, B (Back again)
  // answers 429, then A's answer lands: the newest refresh owns the page, so A changes nothing. Held at the episode
  // list, and at the saved point (the file's /api/playback ask). Then a current answer shows the pill again.
  for (const held of [H_PATH, '/api/playback/41']) {
    const answers = Object.assign(hTracks(), { [H_PATH]: hVerdict() });
    const t = await hTv(answers);
    await hTitle(t);
    assert.ok(hPill(t), `${held}: the fresh answer shows it`);
    // The next GET of `held` (refresh A's) waits for release(); asks after it get the usual answer.
    let release;
    const usual = held === H_PATH ? hVerdict() : reply(404, { detail: 'none' });
    await hWatchThenBack(t, 300, async () => {
      answers[held] = (req) => (release || req.method !== 'GET' ? usual : new Promise((r) => { release = r; }));
    });
    assert.ok(release, `${held}: refresh A is out, held`);
    assert.ok(!hPill(t), `${held}: none while A is out`);
    const asks = t.asked(/\/episodes$/).length;
    await hWatchThenBack(t, 600, async () => {
      answers[H_PATH] = () => reply(429, { detail: 'Too many requests' });
      if (held !== H_PATH) answers[held] = () => reply(404, { detail: 'none' });
    });
    assert.equal(t.asked(/\/episodes$/).length, asks + 1, `${held}: B asked once`);
    assert.ok(!hPill(t), `${held}: none after B's 429`);
    release(held === H_PATH ? hVerdict() : { position: 300, duration: H_DURATION, updated_at: 1 });
    for (let i = 0; i < 6; i++) await t.flush();
    assert.ok(!hPill(t), `${held}: A's late answer brings none back`);
    assert.equal(t.asked(/\/episodes$/).length, asks + 1, `${held}: no extra asks`);
    // A genuine current positive still works, and Play still opens file 41.
    answers[H_PATH] = hVerdict();
    const before = t.sessions.length;
    await hWatchThenBack(t, 900);
    assert.ok(hPill(t), `${held}: a current answer shows it`);
    assert.equal(t.asked(/\/episodes$/).length, asks + 2, `${held}: one ask per refresh`);
    assert.equal(t.sessions[before].path, '/api/media/41/hls', `${held}: Play opens file 41`);
    assert.equal(t.screen(), 'title');
    assert.ok(hRail(t), `${held}: the rail is drawn`);
  }
  // The same race held at the asks after the list. S2 E1 watched to the end, and the new list names S2 E2: on this TV
  // (file 42), its saved point is asked once the list is in; not here, the server's word on what follows S2 E1 is
  // (/display). The page's own list picked S2 E1 for both.
  for (const held of ['/api/playback/42', '/api/media/41/display']) {
    const here = held !== '/api/media/41/display';
    const two = { episodes: [hVerdict().episodes[0], Object.assign(hVerdict({}, here ? [42] : []).episodes[0],
      { episode: 2, title: 'Two' }, here ? {} : { status: 'missing', subtitle_ready: false, released: '' })] };
    const ep2 = Object.assign(hEp(), { episodes: [2], media: Object.assign(hEp().media, { id: 42, title: 'VIP S02E02', rel_path: 'VIP (2024)/Season 02/VIP S02E02.mkv' }) });
    const answers = Object.assign(hTracks(), { [H_PATH]: hVerdict() });
    const t = await tv({ library: [{ kind: 'series', name: 'VIP', year: '2024', title: H_SHOW, files: here ? [hEp(), ep2] : [hEp()] }], answers,
      session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }),
      info: { duration: H_DURATION, mode: 'remux', language: 'en', audio: [{ language: 'es', default: true }] } });
    await hTitle(t);
    assert.ok(hPill(t), `${held}: the fresh answer shows it`);
    const usual = answers[held] || reply(404, { detail: 'none' });
    let release;
    await hWatchThenBack(t, H_DURATION - 60, async () => {
      answers[H_PATH] = two;
      answers[held] = (req) => (release || req.method !== 'GET' ? usual : new Promise((r) => { release = r; }));
    });
    assert.ok(release, `${held}: refresh A waits on it after the list, held`);
    assert.ok(!hPill(t), `${held}: none while A is out`);
    const asks = t.asked(/\/episodes$/).length, at = new RegExp(held + '$'), waits = t.asked(at).length;
    await hWatchThenBack(t, 600, async () => { answers[H_PATH] = () => reply(429, { detail: 'Too many requests' }); });
    assert.equal(t.asked(/\/episodes$/).length, asks + 1, `${held}: B asked once`);
    assert.ok(!hPill(t), `${held}: none after B's 429`);
    release(here ? { position: 0, duration: H_DURATION, updated_at: 1 } : hDisplay);
    for (let i = 0; i < 6; i++) await t.flush();
    assert.ok(!hPill(t), `${held}: A's late answer brings none back`);
    assert.equal(t.asked(at).length, waits + (here ? 0 : 1), `${held}: no extra asks (the player's own /display aside)`);
    answers[H_PATH] = two;
    const before = t.sessions.length;
    await hWatchThenBack(t, 900);
    assert.ok(hPill(t), `${held}: a current answer shows it`);
    assert.equal(t.sessions[before].path, '/api/media/41/hls', `${held}: Play opens file 41`);
    assert.equal(t.asked(/\/episodes$/).length, asks + 2, `${held}: one ask per refresh`);
  }
});

test('H3. a forced pick hides the pill; a full pick in that language keeps it, and the player shows those captions', async () => {
  for (const [forced, want] of [[true, false], [false, true]]) {
    const t = await hTv(Object.assign(hTracks(), { [H_PATH]: hVerdict() }));
    t.storage.set(H_KEY, JSON.stringify({ language: 'en', forced }));
    await hTitle(t);
    assert.equal(hPill(t), want, `forced ${forced}`);
    hRail(t)._activate(); await t.flush(); await t.answer(); await t.manifest(); await t.plays(10);
    if (want) assert.equal(t.H.screens.player.el.querySelector('.subs').textContent, 'First', 'the pill\'s captions play');
  }
});

test('H4. the player\'s own show key: Off under the library\'s "VIP (2024)" or an escaped name hides the pill', async () => {
  // The library names the show "VIP (2024)", the catalog "VIP"; the player keeps the pick under the library's name.
  for (const key of ['cs-tv:audio:viewer:vip (2024):subs', H_KEY]) {
    const answers = Object.assign(hTracks(), { [H_PATH]: hVerdict(), ['/api/entertainment/title/series/' + H_SHOW.id]: H_SHOW });
    const t = await hTv(answers, Object.assign({}, H_SHOW, { title: 'VIP (2024)' }));
    t.storage.set(key, 'off');
    await hTitle(t);
    assert.ok(!hPill(t), `Off under ${key}`);
  }
  // The library's title HTML-escaped, the page's decoded.
  const encoded = Object.assign({}, H_SHOW, { title: 'Salt &amp; Pepper' });
  const answers = Object.assign(hTracks(), { [H_PATH]: hVerdict(), ['/api/entertainment/title/series/' + H_SHOW.id]: encoded });
  for (const key of ['cs-tv:audio:viewer:salt &amp; pepper:subs', 'cs-tv:audio:viewer:salt & pepper:subs']) {
    const t = await hTv(answers, encoded, 'Salt &amp; Pepper');
    t.storage.set(key, 'off');
    await hTitle(t, Object.assign({}, encoded, { title: 'Salt & Pepper' }));
    assert.ok(!hPill(t), `Off under ${key}`);
  }
});

test('H5. only `subtitle_ready === true` with a known two-letter language', async () => {
  const no = [[{ subtitle_language: undefined }], [{ subtitle_language: null }], [{ subtitle_language: '' }],
    [{ subtitle_language: '  ' }], [{ subtitle_language: true }], [{ subtitle_language: {} }], [{ subtitle_language: 'und' }],
    [{ subtitle_language: 'xx' }], [{ subtitle_language: 'EN' }], [{ subtitle_language: ' en' }], [{ subtitle_language: ['en'] }],
    [{ subtitle_ready: 'true' }], [{ subtitle_ready: 1 }], [{ subtitle_ready: false }]];
  for (const [fields, want] of no.map(([f]) => [f, false]).concat([[{ subtitle_language: 'en' }, true], [{ subtitle_language: 'es' }, true]])) {
    const t = await hTv(Object.assign(hTracks(), { [H_PATH]: hVerdict(fields) }));
    await hTitle(t);
    assert.equal(hPill(t), want, JSON.stringify(fields));
    const before = t.requests.length;
    hRail(t)._activate(); await t.flush();
    assert.equal(t.sessions[0].path, '/api/media/41/hls', 'Play opens the file at once');
    const upTo = t.requests.slice(before, t.requests.findIndex((r) => /\/hls$/.test(r.path)) + 1);
    assert.ok(upTo.length && !upTo.some((r) => /subtitle/.test(r.url)), 'nothing about subtitles first');
    assert.equal(t.sessions[0].at, t.requests[before].at, 'no wait before the stream');
  }
});

// The episode rail: E1-E6 here (file 7700+n), E7 not here. Each row has the server's own fields for this viewer, and
// `media_ids` names the file the answer is for: a ready episode has exactly the one file here (#792); a missing one is
// never ready and has none.
const SHOW = 'Kilo';
const RAIL = [
  { subtitle_ready: true, subtitle_language: 'en' }, // E1: the pill (no pick, or English kept)
  { subtitle_ready: true, subtitle_language: 'es' }, // E2: the pill (no pick, or Spanish kept)
  { subtitle_ready: true, subtitle_language: 'en', media_ids: [99] }, // E3: the answer is for another file
  { subtitle_ready: false, subtitle_language: 'en' },
  { subtitle_ready: 'true', subtitle_language: 'en' },
  { subtitle_ready: true, subtitle_language: 'und' },
  { subtitle_ready: false, subtitle_language: 'en', status: 'missing', media_ids: [] }, // E7, not here
];
const HERE = 6;
function railAnswers() {
  const title = { id: 'tt4200077', kind: 'series', title: SHOW, year: '2024' };
  const files = RAIL.slice(0, HERE).map((_, i) => ({ season: 1, episodes: [i + 1], position: 0, duration: 2580, played_at: 0,
    media: { id: 7701 + i, title: `${SHOW} S01E0${i + 1}`, kind: 'video', rel_path: `Shows/${SHOW}/S01E0${i + 1}.mkv`, size: 1, mtime: 1,
      duration: 2580, position: 0 } }));
  const episodes = RAIL.map((fields, i) => Object.assign({ season: 1, episode: i + 1, title: 'Episode ' + (i + 1),
    released: '2024-01-01', status: 'ready', media_ids: [7701 + i] }, fields));
  return { '/api/auth/session': SESSION,
    '/api/library': { items: [{ kind: 'series', name: SHOW, title, files }], total: 1, page: 1, page_size: 100 },
    '/api/library/series/tt4200077/episodes': { episodes },
    '/api/entertainment/title/series/tt4200077': Object.assign({ episodes }, title) };
}

async function start(answers, viewport, storage) {
  const b = await launch({ answers, viewport, staticDir: WWW, storage });
  await b.send('Page.navigate', { url: 'http://clearstream.test/static/index.html' });
  await b.waitFor(() => document.querySelector('.screen.active .is-focus'), { what: 'Home with the focus' });
  await wait(600);
  return b;
}
async function press(b, k, n = 1) {
  for (let i = 0; i < n; i++) await b.key(k);
  await wait(450);
}

// Each Continue card: its name, whether its words carry the pill, and the geometry the pill must not change.
function continueCards() {
  const s = document.querySelector('.screen.active').getBoundingClientRect().width / 1920;
  return Array.from(document.querySelectorAll('.screen.active .row[data-row="continue"] .card, .screen.active [data-row="continue"] .card'))
    .filter((c, i, all) => all.indexOf(c) === i).map((card) => {
      const sub = card.querySelector('.caption .sub'), pill = sub && sub.querySelector('.cc');
      // Layout sizes (offset*, before the focused card's grow); the pill against its card and caption, and how far its
      // 2 px border reaches past its line (into the caption's 18 px bottom padding).
      const r = card.getBoundingClientRect(), sr = sub.getBoundingClientRect(), pr = pill && pill.getBoundingClientRect();
      const cr = card.querySelector('.caption').getBoundingClientRect(), k = r.width / card.offsetWidth;
      return { name: card.getAttribute('aria-label'), pill: !!pill, text: pill && pill.textContent,
        role: pill && pill.getAttribute('role'), label: pill && pill.getAttribute('aria-label'),
        cardH: card.offsetHeight, subH: sub.offsetHeight, captionH: card.querySelector('.caption').offsetHeight,
        inside: !pr || (pr.left >= r.left - 0.5 && pr.right <= r.right + 0.5 && pr.top >= cr.top && pr.bottom <= cr.bottom),
        past: pr ? Math.max(0, sr.top - pr.top, pr.bottom - sr.bottom) / k / s : 0,
        font: pill && getComputedStyle(pill).fontFamily, color: pill && getComputedStyle(pill).color, ink: getComputedStyle(sub).color };
    });
}
function railCards() {
  const s = document.querySelector('.screen.active').getBoundingClientRect().width / 1920;
  return Array.from(document.querySelectorAll('.screen.active .ep')).map((ep) => {
    const where = ep.querySelector('.where'), pill = where && where.querySelector('.cc');
    const wr = where && where.getBoundingClientRect(), pr = pill && pill.getBoundingClientRect();
    return { name: ep.querySelector('b').textContent, pill: !!pill, text: pill && pill.textContent,
      whereH: where && where.offsetHeight, epH: ep.offsetHeight,
      inside: !pr || (pr.right <= wr.right + 0.5 && pr.top >= wr.top - 0.5 && pr.bottom <= wr.bottom + 0.5) };
  });
}
async function openShow(b) {
  await press(b, 'ArrowUp', 7);
  const order = ['home', 'search', 'films', 'series', 'mylist', 'settings'];
  for (let i = 0; i < 10; i++) {
    const at = await b.evaluate(() => document.querySelector('.screen.active .is-focus')?.getAttribute('data-tab') || null);
    if (at === 'series') break;
    await press(b, !at || order.indexOf(at) < order.indexOf('series') ? 'ArrowRight' : 'ArrowLeft');
  }
  await press(b, 'Enter');
  await b.waitFor(() => document.querySelector('.screen.active .cards-grid .card'), { what: 'the series grid' });
  await press(b, 'ArrowDown');
  await press(b, 'Enter');
  await b.waitFor(() => document.querySelectorAll('.screen.active .ep').length >= 7, { what: 'the episode rail' });
  await wait(400);
}

for (const viewport of [{ width: 1920, height: 1080 }, { width: 1280, height: 720 }]) {
  test(`C1. ${viewport.height}p Continue watching: no CC ✓ on any card, ordinary or long words; one line, one size`, { skip }, async () => {
    const b = await start(homeAnswers(), viewport, homeStorage());
    try {
      await b.waitFor(() => document.querySelectorAll('.screen.active [data-row="continue"] .card').length >= 10, { what: 'ten Continue cards' });
      const cards = await b.evaluate(continueCards);
      if (process.env.CC42_LOG) console.log(viewport.height + 'p', JSON.stringify(cards));
      assert.deepEqual(cards.map((c) => [c.name, c.pill]), CASES.map(([show]) => ['Continue ' + show, false]));
      assert.equal(await b.evaluate(() => document.querySelectorAll('.screen.active .cc').length), 0, 'no CC ✓ on Home');
      // Ordinary and long words, ready or not: the same one line (R1 measured 26 -> 53 px with the pill), caption, card.
      for (const key of ['subH', 'captionH', 'cardH']) {
        const sizes = new Set(cards.map((c) => c[key]));
        assert.equal(sizes.size, 1, `${key} is the same on every card (${[...sizes]})`);
      }
      assert.ok(cards[0].subH <= 30, `the words keep one line (${cards[0].subH} px)`);
      // The focus walks the row, its ring on screen, the row scrolling as before.
      const ring = () => { const r = document.querySelector('.screen.active .is-focus').getBoundingClientRect();
        return { name: document.querySelector('.screen.active .is-focus').getAttribute('aria-label'), left: r.left, right: r.right, vw: innerWidth }; };
      assert.equal((await b.evaluate(ring)).name, 'Continue Alpha', 'Home opens on the first Continue card');
      for (let i = 1; i < CASES.length; i++) {
        await press(b, 'ArrowRight');
        const at = await b.evaluate(ring);
        assert.equal(at.name, 'Continue ' + CASES[i][0]);
        assert.ok(at.left >= 0 && at.right <= at.vw, `${at.name} is on screen (${at.left.toFixed(0)}..${at.right.toFixed(0)})`);
      }
      assert.deepEqual(b.requests.filter((r) => /subtitle/i.test(r.path)), [], 'the pill asks the server nothing more');
      assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
    } finally { await b.close(); }
  });

  test(`C2. ${viewport.height}p episode rail: CC ✓ on a ready file's own answer only; Off, another language or forced hides it`, { skip }, async () => {
    const b = await start(railAnswers(), viewport, { 'cs-tv:who': JSON.stringify({ user: USER, at: Date.now() }) });
    try {
      // [the kept pick (null: none), which episodes show the pill]
      const only = (...n) => RAIL.map((_, i) => n.includes(i + 1));
      for (const [pick, want] of [[null, only(1, 2)], ['off', only()],
        [JSON.stringify({ language: 'es', forced: false }), only(2)], ['eng', only()],
        [JSON.stringify({ language: 'en', forced: true }), only()], [JSON.stringify({ language: 'en', forced: false }), only(1)]]) {
        if (pick != null) {
          await b.evaluate((k, v) => localStorage.setItem(k, v), kept(SHOW), pick);
          await b.send('Page.navigate', { url: 'http://clearstream.test/static/index.html' });
          await b.waitFor(() => document.querySelector('.screen.active .is-focus'), { what: 'Home again' });
          await wait(600);
        }
        await openShow(b);
        const eps = await b.evaluate(railCards);
        if (process.env.CC42_LOG) console.log(viewport.height + 'p ' + pick, JSON.stringify(eps));
        assert.deepEqual(eps.map((e) => e.pill), want, `kept ${pick}`);
        for (const e of eps.filter((x) => x.pill)) {
          assert.equal(e.text, 'CC ✓');
          assert.ok(e.inside, `${e.name}: the pill fits its line`);
        }
        const lines = new Set(eps.filter((e) => e.whereH != null).map((e) => e.whereH));
        assert.equal(lines.size, 1, `the where line is one height with or without the pill (${[...lines]})`);
        assert.equal(new Set(eps.map((e) => e.epH)).size, 1, 'every episode card is one height');
        if (pick == null) {
          // Down twice from Play reaches the rail; the focused episode with its pill stays on screen.
          await press(b, 'ArrowDown', 2);
          const r = await b.evaluate(() => { const el = document.querySelector('.screen.active .is-focus');
            const x = el.getBoundingClientRect(); return { cls: String(el.className), top: x.top, bottom: x.bottom, vh: innerHeight }; });
          assert.match(r.cls, /\bep\b/);
          assert.ok(r.top >= 0 && r.bottom <= r.vh, `the focused episode is on screen (${r.top.toFixed(0)}..${r.bottom.toFixed(0)})`);
        }
      }
      assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
    } finally { await b.close(); }
  });
}

// Reduced motion, at 720p: the pill changes nothing of it. The rows still don't slide and the focused card isn't grown.
test('C3. 720p reduced motion: Home keeps its still rows and unscaled focus, with no pill', { skip }, async () => {
  const b = await start(homeAnswers(), { width: 1280, height: 720 }, homeStorage());
  try {
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    await wait(300);
    const m = await b.evaluate(() => {
      const focus = document.querySelector('.screen.active .is-focus'), rows = document.querySelector('.screen.active .rows');
      return { pill: !!focus.querySelector('.cc'), transform: getComputedStyle(focus).transform,
        rows: getComputedStyle(rows).transitionDuration };
    });
    assert.ok(!m.pill, 'the focused card is Alpha, with no pill (round 2)');
    assert.equal(m.transform, 'none');
    assert.match(m.rows, /^0s/);
    assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
  } finally { await b.close(); }
});

// No Play wait: OK on a card whose answer says ready asks for the stream at once, as on any card; nothing about subtitles first.
test('C4. 1080p: OK on a Continue card with a ready answer starts the stream straight away', { skip }, async () => {
  const b = await start(homeAnswers(), { width: 1920, height: 1080 }, homeStorage());
  try {
    assert.equal(await b.evaluate(() => document.querySelector('.screen.active .is-focus').getAttribute('aria-label')), 'Continue Alpha');
    const before = b.requests.length, at = Date.now();
    await b.key('Enter');
    await b.waitFor(() => true, { what: 'a tick' });
    let hls = -1;
    for (let i = 0; i < 40 && hls < 0; i++) {
      hls = b.requests.findIndex((r, k) => k >= before && /\/hls$/.test(r.path));
      if (hls < 0) await wait(50);
    }
    const ms = Date.now() - at, asked = b.requests.slice(before, hls + 1).map((r) => r.method + ' ' + r.path);
    if (process.env.CC42_LOG) console.log('OK to /hls', ms, 'ms', JSON.stringify(asked));
    assert.ok(hls >= 0, 'OK asks for the stream');
    assert.equal(b.requests[hls].path, '/api/media/9100/hls', 'Alpha\'s next episode');
    assert.ok(!asked.some((x) => /subtitle/i.test(x)), `nothing about subtitles before it (${asked})`);
    assert.ok(ms < 2000, `straight away (${ms} ms)`);
  } finally { await b.close(); }
});
