'use strict';
// Round 13, item 1 (docs/UI.md "Round 13: one episode form"): episodes read differently in different places ("S1 E2",
// "S01E02", "S1 · E2", "1x02"). One form for people: "S1 E2". The real web app in headless Chrome: Home's Continue
// watching, a show's sheet and the player, each fed the server's own forms (the day-8 "S1 · E2 · Title" subtitle the
// installed TV and Android apps still read, a "1x02" file), and every rendered word swept for another form.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_episode_format.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Math.floor(Date.now() / 1000);
// Any form but "S1 E2": "S01E02", "S1 · E2", "1x02", "Season 1 · Episode 2", "S1E2".
const OTHER = /\bS\d{2}E\d{2}\b|\bS\d+ · E\d+|\b\d{1,2}x\d{2}\b|Season \d+ · Episode \d+|\bS\d+E\d+\b/;
const ep = (season, episode) => ({ season, episode, title: `Chapter ${episode}`, released: '2018-03-25T00:00:00Z', overview: '', still: null });
const SHOW = { id: 'tt8100002', kind: 'series', title: 'Larkspur', year: '2018', description: 'A hitman.', poster: null, backdrop: null,
  rating: '', runtime: '30 min', genres: [], cast: [], directors: [], episodes: [ep(1, 1), ep(1, 2), ep(1, 3)] };
const FILE = { id: 51, title: 'Larkspur.1x02.mkv', rel_path: 'TV/Larkspur/Larkspur.1x02.mkv', kind: 'video', size: 1e9, browser_playable: true, mime: 'video/mp4' };
const PLAYBACK = [{ media: FILE, position: 600, duration: 1800, played_at: now - 60, updated_at: now - 60,
  display: { title: 'Larkspur', kind: 'series', title_id: SHOW.id, season: 1, episode: 2, subtitle: 'S1 · E2 · Chapter 2' } }];
const AVAIL = { local: [{ media: FILE, season: 1, episodes: [2], position: 600, duration: 1800, played_at: now - 60 }], downloads: [],
  downloads_error: null, indexing: false, checked_at: 0, version: 'v1', episodes: [], summary: null };
const ANSWERS = {
  '/api/playback': PLAYBACK, '/api/playback/next-up': [],
  [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: AVAIL,
  '/api/media/51/display': { title: 'Larkspur', subtitle: 'S1 · E2 · Chapter 2', kind: 'series' },
  '/api/media/51/playback-info': { audio: [], subtitle_streams: [], downloading: false },
  '/api/playback/51': { position: 600, duration: 1800, updated_at: now }, '/api/media/51/hls': () => new Promise(() => {}),
};
test('one episode form on Home, a show\'s sheet and the player, whatever form the server or the file name gave', { skip }, async () => {
  const b = await launch({ answers: ANSWERS });
  try {
    await b.open('#/home');
    const home = await b.waitFor(() => /S1 E2/.test(document.querySelector('#continue-shelf')?.innerText ?? '') && document.body.innerText,
      { what: 'Continue watching with Larkspur S1 E2' });
    assert.doesNotMatch(home, OTHER, `Home: ${home.match(OTHER)?.[0]}`);
    await b.evaluate((id) => { location.hash = `#/title/series/${id}`; }, SHOW.id); // a hash change: no new page load
    const sheet = await b.waitFor(() => /S1 E2/.test(document.querySelector('#title-dialog[open]')?.innerText ?? '') && document.body.innerText,
      { what: 'the sheet with S1 E2' });
    assert.doesNotMatch(sheet, OTHER, `the sheet: ${sheet.match(OTHER)?.[0]}`);
    await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').click());
    const player = await b.waitFor(() => document.querySelector('#player-dialog[open]') && /S1 E2/.test(document.querySelector('#player-sub')?.textContent ?? '')
      && document.querySelector('#player-dialog').innerText, { what: 'the player titled S1 E2' });
    assert.doesNotMatch(player, OTHER, `the player: ${player.match(OTHER)?.[0]}`);
  } finally {
    await b.close();
  }
});

test('the sweep itself catches each other form', () => {
  for (const other of ['S01E02', 'S1 · E2', '1x02', 'Season 1 · Episode 2', 'S1E2']) assert.match(`Larkspur ${other}`, OTHER, other);
  assert.doesNotMatch('Larkspur S1 E2 · Chapter 2 · 1920x1080 · 4x', OTHER);
});
