'use strict';
// Round 10 area 9's last item (docs/UI.md "Round 10, area 9's last item"): the player's Subtitles menu links to the
// subtitle look, Settings' first card since #354 (Language & subtitles). The audit: no way from the menu to it.
// The desk's review of #366: its BLOCKER (no player menu moved with the arrow keys or a remote once the buttons lost
// `type`, which menuItems read) and the link inside the menu's semantics, both in a real browser: the fake DOM in
// the other player suites doesn't model a button's default type.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_subtitle_look.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const source = fs.readFileSync('app/static/app.js', 'utf8');

// Round 11 area 12 (tests/d30_r11_area12.cjs): no longer a link to Settings, which closed the player mid-episode; the
// look opens in the player. Still only with subtitles, and a menu item.
test('the look is in the Subtitles menu only when there are subtitles, a menu item', () => {
  assert.match(source, /h\("button", \{ class: "player-menu-item[^"]*", role: "menuitem", async onclick\(e\) \{[^]*?\} \}, "Subtitle look…"\)/,
    'before: no link');
});

const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: '', poster: null, backdrop: null,
  genres: [], cast: [], directors: [], episodes: [], runtime: '112 min' };
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, browser_playable: true, mime: 'video/mp4' };
const OWNED = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const ANSWERS = {
  [`/api/entertainment/title/movie/${FILM.id}`]: FILM, [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
  // The file has an English track, so the player draws its Subtitles menu; the stream itself never answers, so the
  // player waits (still loading) instead of showing its error panel, which takes the keys.
  '/api/media/42/playback-info': { audio: [], subtitle_streams: [{ index: 2, language: 'eng' }], downloading: false },
  '/api/media/42/subtitles': [{ id: 's2', label: 'English', language: 'eng' }],
  '/api/media/42/hls': () => new Promise(() => {}),
  // Bug #52: the saved place, as the server answers a file never played (app/routers/playback.py `position`). Left
  // unanswered it was a 404, a failed ask, and since #827 a failed ask is an unknown place: the player showed
  // "Couldn't find where you left off" over itself and never drew its Subtitles menu (docs/PHONE-REOPEN.md).
  '/api/playback/42': (req) => (req.method === 'GET' ? { position: 0, duration: 0, updated_at: 0, server_time: Date.now() / 1000 } : reply(204)),
};
const focused = () => document.activeElement?.textContent.trim();
// The bar's menu button by its words, focused (as Tab would leave it).
const menuButton = (words) => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === words).focus();

async function player() {
  const b = await launch({ answers: ANSWERS });
  // A player that never comes up closes its Chrome before the test fails (bug #52 hung the file with Chrome left open).
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .btn-primary:not(.is-pending)'), { what: 'Play' });
    await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').click());
    await b.waitFor(() => [...document.querySelectorAll('#player-dialog .player-menu-item')].some((n) => n.textContent === 'Subtitle look…'),
      { what: 'the player with its Subtitles menu' });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

test('the desk\'s BLOCKER on #366: Options opened by keyboard takes the focus, and ↓ moves through Speed', { skip, timeout: 60000 }, async () => {
  const b = await player();
  try {
    await b.evaluate(menuButton, 'Options');
    await b.key('Enter');
    // Options holds only Speed here (no other quality, no AirPlay).
    await b.waitFor(() => document.activeElement?.textContent.trim() === 'Speed 1x', { what: 'the focus on Speed (before: it stayed on Options)' });
    await b.key('Enter');
    await b.waitFor(() => document.activeElement?.textContent.trim() === 'Normal (1x)', { what: 'the focus on the speed chosen' });
    for (const want of ['1.25x', '1.5x', '2x', '← Options']) {
      await b.key('ArrowDown');
      assert.equal(await b.evaluate(focused), want, `↓ to ${want} (before: swallowed)`);
    }
  } finally {
    await b.close();
  }
});

test('the Subtitles menu by keyboard: ↓ reaches "Subtitle look…", Space doesn\'t play or pause, Enter opens the look in the player', { skip, timeout: 60000 }, async () => {
  const b = await player();
  try {
    await b.evaluate(menuButton, 'Subtitles');
    await b.key('Enter');
    await b.waitFor(() => document.activeElement?.textContent.trim() === 'Off', { what: 'the focus on Off' });
    for (const want of ['English', 'Subtitle look…']) {
      await b.key('ArrowDown');
      assert.equal(await b.evaluate(focused), want, `↓ to ${want}`);
    }
    // The film's Space shortcut (toggle) leaves a focused link alone, as a focused button; the menu stays open on it.
    const paused = () => document.querySelector('#player-dialog video').paused;
    const before = await b.evaluate(paused);
    await b.key('Space');
    assert.equal(await b.evaluate(paused), before, 'before: Space on the link played or paused the film');
    assert.equal(await b.evaluate(focused), 'Subtitle look…');
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('#player-dialog').open && document.activeElement?.closest('.sub-look'),
      { what: 'the look\'s choices in the player, focused (round 11: Settings no longer opens over the film)' });
  } finally {
    await b.close();
  }
});
