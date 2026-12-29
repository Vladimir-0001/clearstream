'use strict';
// Day 32 (user team P2-6, P2-7) in a real browser (headless Chrome at a phone size with touch; tests/sheet_browser.js).
// G1  A show with two seasons and some episodes here: the episode section keeps the sheet's 20 px gutter on both sides at
//     390 px (the two pickers pushed it 4-14 px past the right one).
// G2  A series' sheet says what Auto-get does in words a phone can read (a tooltip needs a mouse). Day 32 put a standing
//     line under the buttons; #309 (fewer words) took it away: the tap says it, before anything happens.
// G3  The collapsed Search icon keeps no grey circle after a finger's tap (sticky :hover on a touch screen).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_ui_sheet_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const SHOW = { id: 'tt0000050', kind: 'series', title: 'Sandbox Show', year: '2020', description: 'A show about a thing that happens to a person.', poster: null,
  backdrop: null, genres: ['Drama'], cast: [], directors: [], runtime: '25 min',
  episodes: [1, 2, 3, 4].map((n) => ({ season: n > 2 ? 2 : 1, episode: n, title: `Episode ${n} with a long name here`, released: `2020-01-0${n}`, overview: 'Words.' })) };
const COPY = { media: { id: 7, title: 'S01E01.mkv', rel_path: 'x/S01E01.mkv', kind: 'video', size: 1e9, browser_playable: true, mime: 'video/mp4' },
  season: 1, episodes: [1], position: 0, duration: 0, added_by: null };
const AVAIL = { local: [COPY], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  summary: { seasons: 2, ready: 1, specials_ready: 0, missing: 3, downloading: 0, upcoming: 0, unknown: 0, total: 4, complete: false } };
const answers = { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: AVAIL, [`/api/follows/${SHOW.id}`]: { following: false } };

async function sheet() {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers });
  await b.open(`#/title/series/${SHOW.id}`);
  await b.waitFor(() => document.querySelector('#title-dialog[open] .episode-toolbar select[aria-label="Episode status"]')?.closest('label')?.hidden === false, { what: 'both pickers' });
  return b;
}

test('G1. the episode section keeps the same gutter on both sides at 390 px', { skip }, async () => {
  const b = await sheet();
  try {
    const r = await b.evaluate(() => {
      const box = (s) => document.querySelector(s).getBoundingClientRect();
      const sec = box('.collection-episodes'), tool = box('.episode-toolbar'), list = box('.episode-list');
      return { vw: innerWidth, sec: [sec.left, sec.right], tool: [tool.left, tool.right], list: [list.left, list.right],
        head: [box('.title-hero-content').left, box('.title-hero-content').right] };
    });
    for (const part of ['sec', 'tool', 'list']) {
      assert.ok(Math.abs(r[part][0] - r.head[0]) < 1, `${part} starts where the hero text does (${r[part][0]} / ${r.head[0]})`);
      assert.ok(Math.abs(r[part][1] - r.head[1]) < 1, `${part} ends where the hero text does (${r[part][1]} / ${r.head[1]})`);
    }
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('G2. a series sheet has no standing Auto-get line; a tap on Auto-get says what it does first (#309)', { skip }, async () => {
  const b = await sheet();
  try {
    const lines = await b.evaluate(() => [...document.querySelectorAll('#title-dialog .play-hint')].filter((n) => !n.hidden).map((n) => n.textContent));
    assert.deepEqual(lines.filter((t) => /Auto-get|new episodes/i.test(t)), [], 'before #309: "Auto-get downloads new episodes by themselves when they air." under the buttons');
    await b.evaluate(() => document.querySelector('#title-dialog [data-follow]').click());
    // The sheet itself is a dialog too: find the Auto-get one by its question.
    const asking = () => [...document.querySelectorAll('dialog[open]')].find((d) => d.querySelector('h2')?.textContent.startsWith('Auto-get'));
    await b.waitFor(`!!(${asking})()`, { what: 'the Auto-get dialog' });
    const said = await b.evaluate(`(${asking})().querySelector('p').textContent`);
    assert.match(said, /^New episodes download to your library by themselves when they air/);
    await b.evaluate(`[...(${asking})().querySelectorAll('button')].find((x) => x.textContent === 'Cancel').click()`);
    await b.waitFor(`!(${asking})()`, { what: 'Cancel closes it' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('G3. the collapsed Search icon keeps no grey circle after a finger tap', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {} });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#global-q')?.getBoundingClientRect().width > 0, { what: 'the search icon' });
    const at = await b.evaluate(() => { const r = document.querySelector('#global-q').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; });
    await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [at] });
    await wait(50);
    await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await wait(500);
    await b.evaluate(() => document.activeElement.blur()); // the search ran and left the box; the finger's :hover stays
    await wait(300);
    const r = await b.evaluate(() => { const q = document.querySelector('#global-q'); return { hover: q.matches(':hover'), bg: getComputedStyle(q).backgroundColor }; });
    assert.equal(r.hover, true, 'the emulated touch leaves :hover on the box, as a phone does');
    assert.equal(r.bg, 'rgba(0, 0, 0, 0)', 'but the collapsed icon draws nothing behind it');
  } finally {
    await b.close();
  }
});

// G4 (round 3): a film with two copies on the NAS, one the health check found damaged. The page is drawn for real (a
// ReferenceError in the version list once broke the whole title page as soon as the health answer arrived).
const FILM = { id: 'tt0000060', kind: 'movie', title: 'Sandbox Film', year: '2020', description: 'A film about a thing.', poster: null, backdrop: null,
  genres: ['Drama'], cast: [], directors: [], runtime: '100 min', episodes: [] };
const film = (id, size) => ({ media: { id, title: `Sandbox.Film.${id}.mkv`, rel_path: `Films/Sandbox.Film.${id}.mkv`, kind: 'video', size, browser_playable: true, mime: 'video/mp4' },
  season: null, episodes: [], position: 0, duration: 0, added_by: null });
const filmAvail = (...copies) => ({ local: copies, downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  summary: { seasons: 0, ready: copies.length, specials_ready: 0, missing: 0, downloading: 0, upcoming: 0, unknown: 0, total: 1, complete: true } });
const problem = (id, issues, status = 'bad') => ({ id, title: 'Sandbox Film', subtitle: '', status, size: 1, checked_at: 1, issues, replace: { kind: 'movie', title_id: FILM.id }, played: [] });
const CUT = { code: 'truncated', severity: 'bad', message: 'The file stops at 12:04 of 45:00; the rest is missing' };
const GLITCH = { code: 'decode_errors', severity: 'bad', message: '3 decoding errors in short samples at 9:49, 49:07, 1:28:25; the picture or sound may glitch there' };

// Bugfinder #273: the damage words are the administrator's (a member's copy that plays is just a film).
const SESSION = (admin) => ({ authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin });
async function filmSheet(items, admin = true) {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: { '/api/auth/session': SESSION(admin),
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM, [`/api/entertainment/availability/movie/${FILM.id}`]: filmAvail(film(7, 2e9), film(8, 1e9)),
    [`/api/follows/${FILM.id}`]: { following: false }, '/api/health': { items, counts: {}, checked_at: 1 } } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelectorAll('#title-dialog[open] .local-match').length === 2, { timeout: 10000, what: 'both copies listed' });
    await wait(800); // the health answer redraws the list
    return b;
  } catch (e) {
    await b.close(); // a failing page must not leave its browser holding the test open
    throw e;
  }
}
const listed = (b) => b.evaluate(() => [...document.querySelectorAll('#title-dialog .local-match')].map((n) => n.querySelector('small').textContent));

test('G4. a film\'s other versions carry a short tag when damaged; the copy under Play does not (its words are under Play)', { skip }, async () => {
  const b = await filmSheet([problem(8, [CUT, GLITCH])]);
  try {
    const rows = await listed(b);
    assert.equal(rows.length, 2, 'the page is still drawn');
    assert.ok(!/Incomplete|glitch|Damaged/i.test(rows[0]) && /^Ready to watch/.test(rows[0]), `the bigger copy is under Play and fine: ${rows[0]}`);
    assert.match(rows[1], /^Incomplete/, `the damaged other copy: ${rows[1]}`);
    assert.ok(!/Ready to watch/.test(rows[1]), 'it is not called ready');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('G4. the copy under Play keeps its own words and no tag; a glitchy other copy says "May glitch"', { skip }, async () => {
  const b = await filmSheet([problem(7, [CUT]), problem(8, [GLITCH])]);
  try {
    const rows = await listed(b);
    assert.ok(/^Ready to watch/.test(rows[0]), `no tag on the copy under Play: ${rows[0]}`);
    assert.match(rows[1], /^May glitch/);
    const hint = await b.evaluate(() => document.querySelector('#title-dialog .play-hint')?.textContent ?? '');
    assert.match(hint, /This copy stops at 12:04\./, `under Play: ${hint}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// Desk review r1 of #1126: a copy that stops short is still everyone's news, with Find another copy beside Play.
test('G4. bugfinder #273: a member sees no glitch tag, but the copy under Play that stops short says so', { skip }, async () => {
  const b = await filmSheet([problem(7, [CUT]), problem(8, [GLITCH])], false);
  try {
    const rows = await listed(b);
    assert.ok(rows.every((r) => /^Ready to watch/.test(r) && !/Incomplete|glitch|Damaged/i.test(r)), `no tags: ${rows}`);
    const hint = await b.evaluate(() => document.querySelector('#title-dialog .play-hint')?.textContent ?? '');
    assert.match(hint, /This copy stops at 12:04\./, `under Play: ${hint}`);
    assert.doesNotMatch(hint, /glitch/i, `under Play: ${hint}`);
    const actions = await b.evaluate(() => [...document.querySelectorAll('#title-dialog .hero-actions button')].map((n) => n.textContent.trim()));
    assert.ok(actions.includes('Find another copy'), `beside Play: ${actions}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
