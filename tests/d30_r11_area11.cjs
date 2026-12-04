'use strict';
// Round 11 area 11 (docs/UI.md "Round 11, area 11: the series sheet's Play is built once"). UX pass 2: a series sheet's
// main button was re-created 6 times in 70–108 ms, its words going Get & play → Play → … → "Resume S2 E5 · 20:02", so
// a library show briefly said "Get & play" and a keyboard user's focus on it was dropped. Now one button for the sheet's
// life, its words changed in place: at most two values over the open, the second the final one.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_r11_area11.cjs
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ep = (season, episode) => ({ season, episode, title: `Ep ${season}.${episode}`, released: '2020-01-01T00:00:00Z', overview: '', still: null });
const SHOW = { id: 'tt0000050', kind: 'series', title: 'Test Show', year: '2020', description: 'A show.', poster: null, backdrop: null,
  rating: '', runtime: '50 min', genres: [], cast: [], directors: [], episodes: [ep(1, 1), ep(1, 2), ep(2, 1), ep(2, 2)] };
const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0, version: 'v1', episodes: [], summary: null };
const media = (id, s, e) => ({ id, title: `Test.Show.S0${s}E0${e}.mkv`, rel_path: `TV/Test.Show.S0${s}E0${e}.mkv`, kind: 'video', size: 1e9,
  browser_playable: true, mime: 'video/mp4' });
const now = Date.now() / 1000;
const MIDWAY = { ...NOTHING, local: [
  { media: media(61, 1, 1), season: 1, episodes: [1], position: 3000, duration: 3000, played_at: now - 86400 },
  { media: media(62, 2, 2), season: 2, episodes: [2], position: 1200, duration: 3000, played_at: now - 3600 },
] };
const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
// Home's row holds the show, so its "In library" marks (ownedTitles) are in before the sheet opens, as on the beta.
const CARD = { ...SHOW, episodes: undefined };
const HOME = { hero: null, for_you: [CARD], explore: [] };
const LIBRARY = { items: [{ title: { kind: 'series', id: SHOW.id, title: SHOW.title }, files: [{ id: 61 }] }], total: 1, page: 1, page_size: 100 };
// The beta's Library health has problems listed, so each render's health answer redraws the sheet once more.
const HEALTH = { counts: { ok: 0, warning: 1, bad: 0, unreadable: 0, unchecked: 0 }, total: 1, version: 1, checking: null,
  items: [{ id: 999, status: 'warning', issues: [] }] };
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';

// Every value the main button's words take, and every node it is, from the open on (a MutationObserver).
async function watchOpen(b, hash) {
  await b.evaluate((h) => {
    window.__seen = []; window.__nodes = [];
    const rec = () => {
      const el = document.querySelector('#title-dialog[open] .hero-actions .btn-primary');
      if (!el) return;
      if (!window.__nodes.includes(el)) window.__nodes.push(el);
      const t = el.textContent.trim();
      if (window.__seen.at(-1) !== t) window.__seen.push(t);
    };
    new MutationObserver(rec).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true });
    location.hash = h;
  }, hash);
}

for (const [name, avail, final] of [['a library show mid-season', MIDWAY, 'Resume S2 E2 · 20:00'], ['a show not in the library', NOTHING, 'Get & play S1 E1']]) {
  test(`area 11: ${name}: one button, at most two words, the second final`, { skip }, async () => {
    const answers = { [`/api/entertainment/title/series/${SHOW.id}`]: later(60, SHOW), [`/api/entertainment/availability/series/${SHOW.id}`]: later(40, avail),
      '/api/entertainment/recommendations': HOME, '/api/health': HEALTH };
    if (avail === MIDWAY) answers['/api/library'] = LIBRARY;
    const b = await launch({ answers });
    try {
      await b.open('#/home');
      await b.waitFor(() => document.querySelector('.shelf .card'), { what: 'Home\'s row' });
      await b.waitFor(() => document.querySelector('.poster-badge.is-owned') || !document.querySelector('#view-home .card'), { what: 'the library marks', timeout: 5000 })
        .catch(() => {}); // a show not in the library gets none
      await watchOpen(b, `#/title/series/${SHOW.id}`);
      await b.waitFor((sel, want) => document.querySelector(sel)?.textContent.trim() === want, { what: final }, PRIMARY, final);
      // a second for a late answer to redraw it again
      await new Promise((r) => setTimeout(r, 1000));
      const { seen, nodes } = await b.evaluate(() => ({ seen: window.__seen, nodes: window.__nodes.length }));
      assert.equal(nodes, 1, `one button node over the open (before: ${nodes} distinct nodes)`);
      assert.ok(seen.length <= 2 && seen.at(-1) === final, `at most two words, the second final: ${JSON.stringify(seen)}`);
      if (avail === MIDWAY) assert.notEqual(seen[0], 'Get & play', 'a library show never says "Get & play"');
    } finally {
      await b.close();
    }
  });
}

test('area 11: a keyboard user\'s focus on the waiting button stays on it when the answer draws the real one', { skip }, async () => {
  // The library answers late; the focus moves to the waiting button meanwhile (as Tab would put it there).
  let release;
  const held = new Promise((r) => { release = r; });
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW,
    [`/api/entertainment/availability/series/${SHOW.id}`]: () => held.then(() => MIDWAY) } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor((sel) => document.querySelector(sel)?.classList.contains('is-pending'), { what: 'the waiting button' }, PRIMARY);
    await b.evaluate((sel) => { window.__first = document.querySelector(sel); window.__first.focus(); }, PRIMARY);
    release();
    await b.waitFor((sel) => /^Resume S2 E2/.test(document.querySelector(sel)?.textContent.trim() ?? ''), { what: 'Resume S2 E2' }, PRIMARY);
    const kept = await b.evaluate((sel) => ({ same: document.querySelector(sel) === window.__first, focus: document.activeElement === window.__first }), PRIMARY);
    assert.deepEqual(kept, { same: true, focus: true }, 'before: a new button, and the focus fell to the sheet');
  } finally {
    await b.close();
  }
});

test('area 11 guard: the box doesn\'t move when the real words land (round 10 area 2 still holds on a series)', { skip }, async () => {
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW,
    [`/api/entertainment/availability/series/${SHOW.id}`]: later(1500, NOTHING) } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor((sel) => document.querySelector(sel)?.classList.contains('is-pending'), { what: 'the waiting button' }, PRIMARY);
    await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity),
      { what: 'the sheet settled' });
    const box = (sel) => { const r = document.querySelector(sel).getBoundingClientRect(); return [r.x, r.y, r.height].map(Math.round).join(' '); };
    const first = await b.evaluate(box, PRIMARY);
    await b.waitFor((sel) => document.querySelector(sel)?.textContent.trim() === 'Get & play S1 E1', { what: 'the answer' }, PRIMARY);
    assert.equal(await b.evaluate(box, PRIMARY), first, 'the same place and height');
  } finally {
    await b.close();
  }
});
