'use strict';
// Round 11 area 14 (docs/UI.md "Round 11, area 14: focus always comes home"). UX pass 2, real key presses at 1920x1080:
// Escape from the player left the focus on <body>; Escape from the account menu put it on the search field; ArrowDown
// on a row's tile scrolled the page 40 px and the focus stayed; the avatar picker was 32 Tab stops. Trusted keys in
// headless Chrome (tests/sheet_browser.js): the fake DOM models neither focus nor a popover's light dismiss.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_r11_area14.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const now = Math.floor(Date.now() / 1000);
const media = (id) => ({ id, title: `Film.${id}.mkv`, rel_path: `Films/Film.${id}.mkv`, kind: 'video', size: 1e9, browser_playable: true, mime: 'video/mp4' });
// Four films under way (Continue watching), and four picks (For you).
const PLAYBACK = [1, 2, 3, 4].map((i) => ({ media: media(40 + i), position: 600, duration: 6000, played_at: now - i * 60, updated_at: now - i * 60,
  display: { title: `Film ${i}`, kind: 'movie' } }));
const pick = (i) => ({ id: `tt000010${i}`, kind: 'movie', title: `Pick ${i}`, year: '2020', poster: null, backdrop: null, genres: [], rating: '' });
let saved = 0;
const ANSWERS = {
  // Each save of a point is a new list (the server's answer after a play), as on the beta, so Home redraws the row.
  '/api/playback': () => PLAYBACK.map((p) => ({ ...p, position: p.position + saved })),
  '/api/playback/next-up': [],
  '/api/entertainment/recommendations': { hero: null, for_you: [1, 2, 3, 4].map(pick), explore: [] },
  '/api/media/42/hls': () => new Promise(() => {}),
  '/api/media/43/hls': () => new Promise(() => {}),
};
for (const id of [41, 42, 43, 44]) {
  ANSWERS[`/api/playback/${id}`] = (req) => { if (req.method !== 'GET') saved += 1; return { position: 600, duration: 6000, updated_at: now }; };
  ANSWERS[`/api/media/${id}/playback-info`] = { audio: [], subtitle_streams: [], downloading: false };
}
const focus = () => {
  const a = document.activeElement;
  return a === document.body ? 'body' : (a.getAttribute('aria-label') || a.className || a.tagName).trim();
};
// Home, after the page's first frames: route() puts the focus on #main in one, which a key press before it loses
// (tests/d30_p0_avatar.cjs; a person can't press that early).
const home = async (b) => {
  await b.open('#/home');
  await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
};
const cards = (row) => [...document.querySelectorAll(`section.shelf[aria-label="${row}"] .card`)].map((c) => c.getAttribute('aria-label'));

test('area 14: Escape from the player puts the focus back on the tile that opened it, after Home redraws the row', { skip }, async () => {
  saved = 0;
  const b = await launch({ answers: ANSWERS, viewport: { width: 1920, height: 1080 } });
  try {
    await home(b);
    // Batch C2 promotes Film 1 into .continuity-surface; Films 2..4 stay in Continue watching shelf (4 total).
    await b.waitFor((r) => document.querySelectorAll('#continue-shelf .continuity-surface').length === 1
      && document.querySelectorAll(`section.shelf[aria-label="${r}"] .card`).length === 3, { what: 'Continue watching' }, 'Continue watching');
    const tile = (await b.evaluate(cards, 'Continue watching'))[1];
    await b.evaluate((t) => { window.__tile = document.querySelector(`.card[aria-label="${t}"]`); window.__tile.focus(); }, tile);
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('#player-dialog').open, { what: 'the player' });
    // A while of watching: Home's minute-old list is stale when the player closes, so Home asks again and redraws the
    // row (on the beta, the points the film saved did the same).
    await b.evaluate(() => { const real = Date.now; Date.now = () => real() + 120000; });
    await b.key('Escape');
    await b.waitFor(() => !document.querySelector('#player-dialog').open, { what: 'the player closed' });
    await b.waitFor(() => !window.__tile.isConnected, { what: 'the row redrawn' });
    assert.equal(await b.evaluate(focus), tile, 'before: the focus fell to <body>');
  } finally {
    await b.close();
  }
});

// The audit's way there: the menu opened with Enter, then Tab through it. Past its last item the focus went on to the
// search field (the next thing after the avatar) with the menu still open, and Escape then left it there (or on
// <body>). A guard first: Escape inside the menu returns to the avatar (the popover's own rule, kept).
test('area 14 guard: Escape inside the account menu puts the focus back on the avatar', { skip }, async () => {
  const b = await launch({ answers: ANSWERS, viewport: { width: 1920, height: 1080 } });
  try {
    await home(b);
    await b.evaluate(() => document.querySelector('.avatar-btn').focus());
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('#account-menu').matches(':popover-open') && document.querySelector('#account-menu').contains(document.activeElement), { what: 'the menu, focused' });
    await b.key('Escape');
    await b.waitFor(() => !document.querySelector('#account-menu').matches(':popover-open'), { what: 'the menu closed' });
    assert.equal(await b.evaluate(() => document.activeElement === document.querySelector('.avatar-btn')), true, `the focus went to ${await b.evaluate(focus)}`);
  } finally {
    await b.close();
  }
});

test('area 14: Tab past the account menu\'s last item closes it, so Escape never lands in the search field', { skip }, async () => {
  const b = await launch({ answers: ANSWERS, viewport: { width: 1920, height: 1080 } });
  try {
    await home(b);
    await b.evaluate(() => document.querySelector('.avatar-btn').focus());
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('#account-menu').contains(document.activeElement), { what: 'the menu, focused' });
    for (let i = 0; i < 40 && await b.evaluate(() => document.querySelector('#account-menu').contains(document.activeElement)); i++) await b.key('Tab');
    const out = await b.evaluate(() => ({ open: document.querySelector('#account-menu').matches(':popover-open'), at: document.activeElement.id }));
    assert.equal(out.open, false, `before: still open, the focus in #${out.at}`);
  } finally {
    await b.close();
  }
});

test('area 14: ↓ from Continue watching\'s second tile goes to For you\'s second tile, ↑ comes back', { skip }, async () => {
  const b = await launch({ answers: ANSWERS, viewport: { width: 1920, height: 1080 } });
  try {
    await home(b);
    await b.waitFor((r) => document.querySelectorAll(`section.shelf[aria-label="${r}"] .card`).length === 4, { what: 'For you' }, 'For you');
    // Batch C2 promotes Film 1 into .continuity-surface; Films 2..4 stay in Continue watching shelf (4 total).
    await b.waitFor((r) => document.querySelectorAll('#continue-shelf .continuity-surface').length === 1
      && document.querySelectorAll(`section.shelf[aria-label="${r}"] .card`).length === 3, { what: 'Continue watching' }, 'Continue watching');
    const [cw, fy] = [await b.evaluate(cards, 'Continue watching'), await b.evaluate(cards, 'For you')];
    await b.evaluate((t) => document.querySelector(`.card[aria-label="${t}"]`).focus(), cw[1]);
    await b.key('ArrowDown');
    assert.equal(await b.evaluate(focus), fy[1], 'before: the page scrolled 40 px and the focus stayed');
    await b.key('ArrowUp');
    assert.equal(await b.evaluate(focus), cw[1]);
  } finally {
    await b.close();
  }
});

test('area 14: the 2-part avatar picker has one Tab stop per radio group and arrows move through icons and colors', { skip }, async () => {
  const b = await launch({ answers: ANSWERS, viewport: { width: 1920, height: 1080 } });
  try {
    await home(b);
    await b.click('.avatar-btn');
    await b.waitFor(() => document.querySelector('#account-menu').matches(':popover-open'), { what: 'the menu' });
    await b.click('#menu-avatar');
    await b.waitFor(() => document.querySelector('#avatar-pick').contains(document.activeElement), { what: 'the picker, focused' });
    const group = await b.evaluate(() => ({
      role: document.querySelector('#avatar-pick').getAttribute('role'),
      groups: document.querySelectorAll('#avatar-pick [role=radiogroup]').length,
      faces: document.querySelectorAll('#avatar-pick .avatar-faces [role=radio]').length,
      colors: document.querySelectorAll('#avatar-pick .avatar-colors [role=radio]').length,
      checked: document.querySelectorAll('#avatar-pick [aria-checked=true]').length,
      stops: [...document.querySelectorAll('#avatar-pick button')].filter((n) => n.tabIndex >= 0).length,
    }));
    assert.deepEqual(group, { role: 'group', groups: 2, faces: 12, colors: 8, checked: 2, stops: 2 }, '2 radiogroups (12 icons + 8 colors), 1 Tab stop each');
    const before = await b.evaluate(focus);
    await b.key('ArrowRight');
    assert.notEqual(await b.evaluate(focus), before, 'the arrow moves to the next icon');
    await b.key('Tab');
    assert.equal(await b.evaluate(() => document.activeElement.closest('.avatar-colors') !== null), true, 'Tab moves to color swatches');
    await b.key('Tab');
    assert.equal(await b.evaluate(() => document.querySelector('#avatar-pick').contains(document.activeElement)), false, 'next Tab leaves the picker');
  } finally {
    await b.close();
  }
});
