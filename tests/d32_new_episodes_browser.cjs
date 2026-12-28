'use strict';
// Day 32: a downloaded series filled New episodes with one card per episode; at most one card per show (docs/UI.md
// "Day 32: New episodes, one card per show"). Real Chrome at an iPhone's size, the whole web app, every API answer
// canned. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_new_episodes_browser.cjs
// P  a season pack is ONE card with a count, not one per episode
// C  a show already in Continue watching is not in New episodes: its Continue card says "N new"
// S  the row starts at its first card (it kept an old scroll when Home was left and come back to)
// T  a tap opens the show's sheet, Play ready on the first new episode
// R  Home's own redraws ("New picks") leave the row where the viewer put it
// A  another account signing in never shows the last one's "N new" hint or row
// W  the same through the account menu's one-tap switch (#444, /api/auth/switch): no password, no sign-out in between
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');
const { TRACE, READ, lines } = require('./press_trace.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const media = (id, name) => ({ id, title: name, kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1e9 + id, rel_path: name, has_poster: false, browser_playable: true });

// A season pack of six episodes (E3-E8) arrived: what the server answers once per show (?group=show) …
const pack = (extra = {}) => ({
  title_id: 'tt0000100', title: 'Sandbox Farm', poster: null, backdrop: null, count: 6, season: 1, episode: 3, episode_title: 'Ep 3',
  media: media(103, 'S01E03.mp4'), words: '6 new episodes · S1 E3–E8', arrived_at: 1e9, in_continue: false, ...extra,
});
// … and, as the old Home asked for it, once per episode (the base's answer, to show what it drew).
const perEpisode = [8, 7, 6, 5, 4, 3].map((n) => ({
  title_id: 'tt0000100', title: 'Sandbox Farm', poster: null, backdrop: null, season: 1, episode: n, episode_title: `Ep ${n}`,
  media: media(100 + n, `S01E0${n}.mp4`), arrived_at: 1e9 - n }));
// Other shows, so the row has more than one card to scroll.
const other = (n) => pack({ title_id: `tt000020${n}`, title: `Other Show ${n}`, count: 1, season: 1, episode: 1, episode_title: `Pilot ${n}`,
  media: media(200 + n, `O${n}.mp4`), words: 'S1 E1 · Pilot', arrived_at: 1e9 - n });
const resume = (extra = {}) => ({
  media: media(102, 'S01E02.mp4'), position: 600, duration: 1500, played_at: 900,
  display: { title: 'Sandbox Farm', subtitle: 'S1 E2 · Ep 2', kind: 'series', title_id: 'tt0000100', season: 1, episode: 2 }, ...extra });

// The answers for a harness that knows both shapes: the grouped call (this change) and the plain one (the base).
const answers = (grouped, playback = []) => ({
  '/api/follows/new?group=show': grouped,
  '/api/follows/new': perEpisode, // the base's call: six cards for one show
  '/api/playback': playback,
  '/api/playback/next-up': [],
});
const titles = () => [...document.querySelectorAll('#new-shelf .card-title')].map((e) => e.textContent);
// The element's box is the same across two frames (rows and posters are in, nothing is still moving): a click lands.
const steady = (b, selector) => b.waitFor((sel) => new Promise((resolve) => {
  const el = document.querySelector(sel);
  if (!el) return resolve(false);
  const box = () => JSON.stringify(el.getBoundingClientRect());
  const before = box();
  requestAnimationFrame(() => requestAnimationFrame(() => resolve(box() === before)));
}), { what: `a steady ${selector}` }, selector);

test('P. a season pack is one New episodes card with a count', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: answers([pack()]) });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#new-shelf .card'), { what: 'the New episodes row' });
    assert.deepEqual(await b.evaluate(titles), ['Sandbox Farm'], 'before: one card per downloaded episode (6)');
    const card = await b.evaluate(() => {
      const c = document.querySelector('#new-shelf .card');
      return { meta: c.querySelector('.card-meta').textContent, label: c.ariaLabel, badge: c.querySelector('.poster-badge')?.textContent };
    });
    assert.equal(card.meta, '6 new episodes · S1 E3–E8');
    assert.equal(card.label, 'Open Sandbox Farm, 6 new episodes · S1 E3–E8', 'the name says it opens the show');
    assert.equal(card.badge, 'New');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('C. a show already in Continue watching is not listed in New episodes; its Continue card says "N new"', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: answers([pack({ in_continue: true }), other(1)], [resume()]) });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .continue-wrap') && document.querySelector('#new-shelf .card'), { what: 'both rows' });
    assert.deepEqual(await b.evaluate(titles), ['Other Show 1'], 'before: the same show was in both rows');
    const wrap = await b.waitFor(() => {
      const c = document.querySelector('#continue-shelf .continue-wrap .card');
      const badge = c?.querySelector('.poster-badge.is-new');
      return badge ? { badge: badge.textContent, label: c.ariaLabel } : null;
    }, { what: 'the "N new" hint on the Continue card' });
    assert.equal(wrap.badge, '6 new');
    assert.match(wrap.label, /, 6 new$/);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('C2. the only new show being in Continue watching leaves no New episodes row at all', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: answers([pack({ in_continue: true })], [resume()]) });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .poster-badge.is-new'), { what: 'the hint' });
    assert.equal(await b.evaluate(() => document.querySelectorAll('#new-shelf .card').length), 0);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('S. the row starts at its first card, also when Home is left and come back to', { skip }, async () => {
  const many = [pack(), ...[1, 2, 3, 4, 5].map(other)];
  const b = await launch({ ...PHONE, answers: answers(many) });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#new-shelf .card').length === 6, { what: 'six cards' });
    assert.equal(await b.evaluate(() => document.querySelector("#new-shelf .rail").scrollLeft), 0, 'a fresh load starts at the first card');
    // The viewer scrolls to an older card, goes to the library, and comes back.
    await b.evaluate(() => { document.querySelector("#new-shelf .rail").scrollTo({ left: 400, behavior: 'instant' }); });
    assert.ok(await b.evaluate(() => document.querySelector("#new-shelf .rail").scrollLeft) > 100, 'the row scrolled (else this tests nothing)');
    await b.evaluate(() => { location.hash = '#/library'; });
    await b.waitFor(() => document.body.dataset.view === 'library' || location.hash === '#/library', { what: 'the library' });
    await b.evaluate(() => { location.hash = '#/home'; });
    await b.waitFor(() => document.querySelector('#new-shelf .card'), { what: 'Home again' });
    await b.waitFor(() => document.querySelector('#view-home:not([hidden])'), { what: 'Home shown' });
    await b.waitFor(() => document.querySelector('#new-shelf .rail').scrollLeft === 0, { what: 'the row back at its first card (before: still scrolled to the older card)' });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('T. a tap opens the show\'s sheet with Play on the first new episode', { skip }, async () => {
  const title = {
    kind: 'series', id: 'tt0000100', title: 'Sandbox Farm', year: '2021', poster: null, backdrop: null, overview: '',
    episodes: [1, 2, 3, 4, 5, 6, 7, 8].map((n) => ({ season: 1, episode: n, title: `Ep ${n}`, released: '2021-01-01' })),
    seasons: [1],
  };
  const a = {
    ...answers([pack()]),
    '/api/entertainment/title/series/tt0000100': title,
  };
  const b = await launch({ ...PHONE, answers: a });
  try {
    await b.open('#/home');
    await b.evaluate(TRACE); // Day 48: a red run prints what happened to the tap (tests/press_trace.js)
    await steady(b, '#new-shelf .card');
    await b.click('#new-shelf .card');
    await b.waitFor(() => document.querySelector('#title-dialog[open]'), { what: 'the sheet' });
    const play = await b.waitFor(() => {
      const el = document.querySelector('#title-dialog .btn-primary');
      return el && /E3/.test(el.textContent) ? el.textContent.replace(/\s+/g, ' ').trim() : null;
    }, { what: 'Play naming S1 E3' });
    assert.match(play, /S1 E3/);
    assert.deepEqual(await b.errors(), []);
  } catch (e) {
    console.log(`# test T trace:\n${lines(await b.evaluate(READ).catch(() => null))}`);
    throw e;
  } finally { await b.close(); }
});

test('R. New picks redraws Home in place: the row stays where the viewer scrolled it', { skip }, async () => {
  const pick = { kind: 'movie', id: 'tt0000900', title: 'A Pick', year: '2020', poster: null, backdrop: null };
  const recs = { for_you: [pick], explore: [], hero: null, free: null, personalized: true, stale: false };
  const a = { ...answers([pack(), ...[1, 2, 3, 4, 5].map(other)]), '/api/entertainment/recommendations': recs,
    '/api/entertainment/recommendations/refresh': recs };
  const b = await launch({ ...PHONE, answers: a });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#new-shelf .card').length === 6 && document.querySelector('.picks-refresh'), { what: 'the row and New picks' });
    await b.evaluate(() => { document.querySelector('#new-shelf .rail').scrollTo({ left: 400, behavior: 'instant' }); });
    assert.ok(await b.evaluate(() => document.querySelector('#new-shelf .rail').scrollLeft) > 100, 'the row scrolled (else this tests nothing)');
    await b.evaluate(() => document.querySelector('.picks-refresh').click());
    await b.waitFor(() => !document.querySelector('.picks-refresh[aria-busy]') && document.activeElement?.classList.contains('picks-refresh'), { what: 'New picks answered' });
    assert.ok(await b.evaluate(() => document.querySelector('#new-shelf .rail').scrollLeft) > 100, 'before: the row jumped back to its first card');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('A. another account signing in never shows the last one\'s "N new" hint', { skip }, async () => {
  const who = { name: 'sbx-a' };
  let release;
  const held = new Promise((r) => { release = r; });
  const a = {
    '/api/auth/session': () => ({ authenticated: true, setup_required: false, username: 'sbx-a', csrf_token: 'x', admin: false }),
    '/api/auth/logout': { ok: true },
    '/api/auth/login': () => { who.name = 'sbx-b'; return { authenticated: true, setup_required: false, username: 'sbx-b', csrf_token: 'y', admin: false }; },
    // Both accounts have the same show in Continue watching; only the first has new episodes (the second's answer is held).
    '/api/follows/new?group=show': async () => (who.name === 'sbx-a' ? [pack({ in_continue: true })] : (await held, [])),
    '/api/playback': [resume()],
    '/api/playback/next-up': [],
  };
  const b = await launch({ ...PHONE, answers: a });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .poster-badge.is-new'), { what: "A's hint" });
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await b.waitFor(() => document.querySelector('#login-form') && !document.querySelector('#view-login').hidden, { what: 'the sign-in page' });
    await b.evaluate(() => {
      document.querySelector('#login-user').value = 'sbx-b';
      document.querySelector('#login-pass').value = 'pw';
      document.querySelector('#login-form').requestSubmit();
    });
    await b.waitFor(() => document.querySelector('#continue-shelf .continue-wrap'), { what: "B's Continue watching" });
    assert.equal(await b.evaluate(() => document.querySelectorAll('#continue-shelf .poster-badge.is-new').length), 0, "A's hint is on B's card");
    assert.equal(await b.evaluate(() => document.querySelectorAll('#new-shelf .card').length), 0);
    release();
    assert.deepEqual(await b.errors(), []);
  } finally { release(); await b.close(); }
});

test('W. a one-tap switch to another account never shows the last one\'s "N new" hint', { skip }, async () => {
  const who = { name: 'sbx-a' };
  let release;
  const held = new Promise((r) => { release = r; });
  const identity = () => ({ authenticated: true, setup_required: false, username: who.name, csrf_token: `tok-${who.name}`, admin: false,
    accounts: [{ username: who.name === 'sbx-a' ? 'sbx-b' : 'sbx-a', avatar: null, asks: false }] });
  const a = {
    '/api/auth/session': () => identity(),
    '/api/auth/switch': (req) => { who.name = req.body.username; return identity(); },
    // The same show is in both accounts' Continue watching; only A has new episodes (B's answer is held back).
    '/api/follows/new?group=show': async () => (who.name === 'sbx-a' ? [pack({ in_continue: true })] : (await held, [])),
    '/api/playback': [resume()],
    '/api/playback/next-up': [],
  };
  const b = await launch({ ...PHONE, answers: a });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .poster-badge.is-new'), { what: "A's hint" });
    await b.evaluate(() => document.querySelector('#account-menu').showPopover());
    await b.evaluate(() => document.querySelector('#menu-switch .menu-item[aria-label="Switch to sbx-b"]').click());
    await b.waitFor(() => document.querySelector('#menu-username')?.textContent === 'sbx-b' && document.querySelector('#continue-shelf .continue-wrap'), { what: "B signed in, with Continue watching" });
    assert.equal(await b.evaluate(() => document.querySelectorAll('#continue-shelf .poster-badge.is-new').length), 0, "A's hint is on B's card");
    assert.equal(await b.evaluate(() => document.querySelectorAll('#new-shelf .card').length), 0);
    release();
    assert.deepEqual(await b.errors(), []);
  } finally { release(); await b.close(); }
});
