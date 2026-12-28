'use strict';
// Round 11 area 12 (docs/UI.md "Round 11, area 12: subtitle timing and look inside the player"). UX pass 2: Later read
// "Subtitles −0.5 s"; the toasts stacked (4 at once) on top of ⋯ Options; the menu never said the current timing and
// had no Reset; Earlier, Later and "Subtitle look…" sat below 16 languages, out of view, and weren't menu items; and
// "Subtitle look…" closed the player mid-episode. In a real browser: the fake DOM in the player suites models neither
// focus, layout nor the menu's keys.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_r11_area12.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: '', poster: null, backdrop: null,
  genres: [], cast: [], directors: [], episodes: [], runtime: '112 min' };
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, browser_playable: true, mime: 'video/mp4' };
const OWNED = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
// Two lines: A from 0 s to 2 s, B from 1 s to 3 s. The stream never answers, so the clock stays at 0: A shows in sync,
// and nothing once the words come 1 s later (A then starts at 1 s); 1 s earlier shows A and B (both start by 1 s).
const VTT = 'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nLine A\n\n00:00:01.000 --> 00:00:03.000\nLine B\n';
const LANGS = [['English', 'eng'], ['French', 'fre'], ['Spanish', 'spa'], ['German', 'ger']];
const puts = [];
const ANSWERS = {
  [`/api/entertainment/title/movie/${FILM.id}`]: FILM, [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
  '/api/media/42/playback-info': { audio: [], language: 'en', subtitle_streams: LANGS.map(([, language], i) => ({ index: i + 2, language })), downloading: false },
  '/api/media/42/subtitles': LANGS.map(([label, language], i) => ({ id: `s${i}`, label, language })),
  '/api/media/42/subtitles/s0.vtt': text(VTT, 'text/vtt'),
  '/api/media/42/hls': () => new Promise(() => {}),
  // Bug #52: the saved place, as the server answers a file never played (app/routers/playback.py `position`). A 404
  // here is a failed ask, an unknown place since #827: "Couldn't find where you left off" and no Subtitles menu.
  '/api/playback/42': (req) => (req.method === 'GET' ? { position: 0, duration: 0, updated_at: 0, server_time: Date.now() / 1000 } : reply(204)),
  '/api/auth/language': (req) => { puts.push(req.body); return { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false,
    language: 'en', languages: ['en'], subtitle_look: req.body.subtitle_look }; },
};
const items = () => [...document.querySelectorAll('#player-dialog .player-menu[aria-label="Subtitles"] > *')].filter((n) => !n.hidden)
  .map((n) => `${n.getAttribute('role') ?? n.tagName.toLowerCase()}:${n.textContent.trim()}`);
const subsButton = () => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles');
const menuItem = (words) => [...document.querySelectorAll('#player-dialog .player-menu[aria-label="Subtitles"] > *')].find((n) => n.textContent.trim() === words);
const said = () => document.querySelector('#player-dialog .player-subs')?.textContent ?? '';

async function player() {
  const b = await launch({ answers: ANSWERS });
  // A player that never comes up closes its Chrome before the test fails (bug #52 hung the file with Chrome left open).
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .btn-primary:not(.is-pending)'), { what: 'Play' });
    await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').click());
    // The button must exist, not only be not-hidden: `undefined?.hidden` let this pass before the player was built.
    await b.waitFor((f) => { const n = eval(f)(); return n && !n.hidden; }, { what: 'the player with its Subtitles menu' }, `${subsButton}`);
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

test('area 12 / Batch B1: languages first, timing hidden while Off and revealed once a language is on; every one a menu item reached by ↓', { skip, timeout: 60000 }, async () => {
  const b = await player();
  try {
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles').focus());
    await b.key('Enter');
    await b.waitFor(() => document.activeElement?.textContent.trim() === 'Off', { what: 'the focus on Off' });
    assert.deepEqual(await b.evaluate(items), ['menuitemradio:Off', 'menuitemradio:English', 'menuitemradio:French',
      'menuitemradio:Spanish', 'menuitemradio:German', 'menuitem:Subtitle look…'],
    'Batch B1: languages above timing, and timing sync controls stay hidden while Off');
    for (const want of ['English', 'French', 'Spanish', 'German', 'Subtitle look…']) {
      await b.key('ArrowDown');
      assert.equal(await b.evaluate(() => document.activeElement?.textContent.trim()), want, `↓ to ${want}`);
    }
    // Selecting English reveals the timing controls below the languages.
    await b.evaluate((f) => eval(f)('English').click(), `${menuItem}`);
    await b.waitFor((f) => eval(f)() === 'Line A', { what: 'Line A in sync' }, `${said}`);
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles').click());
    assert.deepEqual(await b.evaluate(items), ['menuitemradio:Off', 'menuitemradio:English', 'menuitemradio:French',
      'menuitemradio:Spanish', 'menuitemradio:German', 'p:Timing: in sync', 'menuitem:Earlier', 'menuitem:Later',
      'menuitem:Reset', 'menuitem:Subtitle look…']);
  } finally {
    await b.close();
  }
});

test('area 12: Later twice says "1 s later" and the words come 1 s later; Earlier undoes it; Reset is in sync; one toast, never on a control', { skip, timeout: 60000 }, async () => {
  const b = await player();
  try {
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles').click());
    await b.evaluate((f) => eval(f)('English').click(), `${menuItem}`);
    await b.waitFor((f) => eval(f)() === 'Line A', { what: 'Line A in sync' }, `${said}`);
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles').click());
    const press = (words) => b.evaluate((f, w) => eval(f)(w).click(), `${menuItem}`, words);
    const state = () => b.evaluate((f) => ({ words: eval(f)(), timing: document.querySelector('#player-dialog .player-menu-note')?.textContent,
      toasts: [...document.querySelectorAll('.toast:not(.is-leaving)')].map((t) => t.textContent.trim()) }), `${said}`);
    await press('Later'); await press('Later');
    assert.deepEqual(await state(), { words: '', timing: 'Timing: 1 s later', toasts: ['Subtitles 1 s later'] },
      'before: "Subtitles -1 s", two toasts, and no timing in the menu');
    // The toast's box against every button of the player's bar (⋯ Options, Subtitles, …).
    const overlaps = await b.evaluate(() => {
      const t = document.querySelector('.toast:not(.is-leaving)').getBoundingClientRect();
      return [...document.querySelectorAll('#player-dialog .player-controls button:not([hidden])')].filter((n) => n.offsetParent && !n.closest('.player-menu'))
        .map((n) => [n.getAttribute('aria-label') || n.textContent.trim(), n.getBoundingClientRect()])
        .filter(([, r]) => r.width && r.left < t.right && t.left < r.right && r.top < t.bottom && t.top < r.bottom).map(([name]) => name);
    });
    assert.deepEqual(overlaps, [], 'before: the toast sat on ⋯ Options');
    await press('Earlier'); await press('Earlier'); await press('Earlier'); await press('Earlier');
    assert.deepEqual(await state(), { words: 'Line ALine B', timing: 'Timing: 1 s earlier', toasts: ['Subtitles 1 s earlier'] });
    await press('Reset');
    assert.deepEqual(await state(), { words: 'Line A', timing: 'Timing: in sync', toasts: ['Subtitles in sync'] });
  } finally {
    await b.close();
  }
});

test('area 12: "Subtitle look…" opens in the player: the film stays, paused where it was, and Large changes the words at once', { skip, timeout: 60000 }, async () => {
  puts.length = 0;
  const b = await player();
  try {
    await b.evaluate(() => { window.__video = document.querySelector('#player-dialog video'); window.__at = window.__video.currentTime; });
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles').click());
    await b.evaluate((f) => eval(f)('Subtitle look…').click(), `${menuItem}`);
    await b.waitFor(() => document.querySelector('#player-dialog .player-menu .sub-look'), { what: 'the look in the menu' });
    const size = () => parseFloat(getComputedStyle(document.querySelector('#player-dialog .player-subs')).fontSize);
    const before = await b.evaluate(size);
    const kept = await b.evaluate(() => ({ open: document.querySelector('#player-dialog').open, same: document.querySelector('#player-dialog video') === window.__video,
      paused: window.__video.paused, at: window.__video.currentTime === window.__at, hash: location.hash.includes('system'), focus: document.activeElement?.value }));
    assert.deepEqual(kept, { open: true, same: true, paused: true, at: true, hash: false, focus: 'm' }, 'before: the player closed and Settings opened');
    await b.evaluate(() => document.querySelector('#player-dialog .sub-look input[value="l"]').click());
    assert.ok(await b.evaluate(size) > before * 1.2, 'the words are larger at once');
    await b.waitFor(() => !document.querySelector('#player-dialog .sub-look input:disabled'), { what: 'the look saved' });
    assert.deepEqual(puts, [{ subtitle_look: 'l-shadow' }], 'kept by the account, as Settings keeps it');
    assert.equal(await b.evaluate(() => document.documentElement.dataset.sub), 'l-shadow');
  } finally {
    await b.close();
  }
});

test('the desk\'s review of #374: in the player\'s look, ←/→ change it every time and ↓ reaches Background, by keyboard alone', { skip, timeout: 60000 }, async () => {
  puts.length = 0;
  const b = await player();
  try {
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog button[aria-haspopup="menu"]')].find((n) => n.textContent === 'Subtitles').focus());
    await b.key('Enter');
    await b.waitFor(() => document.activeElement?.textContent.trim() === 'Off', { what: 'the focus on Off' });
    for (let i = 0; i < 5; i++) await b.key('ArrowDown'); // English, Earlier, Later, Reset, Subtitle look…
    assert.equal(await b.evaluate(() => document.activeElement?.textContent.trim()), 'Subtitle look…');
    await b.key('Enter');
    await b.waitFor(() => document.activeElement?.closest?.('.sub-look'), { what: 'the focus in the look' });
    const at = () => ({ in: !!document.activeElement?.closest?.('.sub-look'), value: document.activeElement?.value, sub: document.documentElement.dataset.sub });
    await b.key('ArrowRight');
    await b.waitFor(() => !document.querySelector('#player-dialog .sub-look input:disabled'), { what: 'the first change saved' });
    assert.deepEqual(await b.evaluate(at), { in: true, value: 'l', sub: 'l-shadow' }, 'before: the save dropped the focus to <body>');
    await b.key('ArrowRight');
    await b.waitFor(() => !document.querySelector('#player-dialog .sub-look input:disabled'), { what: 'the second change saved' });
    const second = await b.evaluate(at);
    assert.equal(second.in, true, 'the focus is still in the look');
    assert.notEqual(second.sub, 'l-shadow', 'before: the second → went to the player, not the look');
    await b.key('ArrowDown');
    assert.equal(await b.evaluate(() => document.activeElement?.closest?.('fieldset')?.querySelector('legend')?.textContent), 'Background',
      'before: ↓ from the size jumped to Off at the top');
  } finally {
    await b.close();
  }
});
