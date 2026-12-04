'use strict';
// Round 10 area 5, "the series sheet speaks one language" (docs/UI.md "Round 10, area 5"). The audit: after choosing
// Season 2, Play still read "Get & play S1 E1"; the sheet could open on Season 1 mid-way through a later one.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_area5.cjs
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
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';
const primary = (sel) => document.querySelector(sel)?.textContent.trim();

test('area 5: choosing Season 2 makes Play "Get & play S2 E1"', { skip }, async () => {
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: NOTHING } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor((sel) => /S1 E1/.test(document.querySelector(sel)?.textContent ?? ''), { what: 'Play on S1 E1' }, PRIMARY);
    await b.evaluate(() => {
      const select = document.querySelector('#title-dialog select[aria-label="Season"]');
      select.value = '2';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await b.waitFor((sel) => /S2 E1/.test(document.querySelector(sel)?.textContent ?? ''), { what: 'Play on S2 E1 (before: S1 E1 stayed)' }, PRIMARY);
    assert.equal(await b.evaluate(primary, PRIMARY), 'Get & play S2 E1');
  } finally {
    await b.close();
  }
});

test('area 5: mid-way through Season 2 the sheet opens on Season 2, Play resumes, and picking Season 1 keeps Resume', { skip }, async () => {
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: MIDWAY } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor((sel) => /^Resume S2 E2/.test(document.querySelector(sel)?.textContent.trim() ?? ''), { what: 'Resume S2 E2' }, PRIMARY);
    assert.equal(await b.evaluate(() => document.querySelector('#title-dialog select[aria-label="Season"]').value), '2', 'the season Play is in');
    await b.evaluate(() => {
      const select = document.querySelector('#title-dialog select[aria-label="Season"]');
      select.value = '1';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    assert.match(await b.evaluate(primary, PRIMARY), /^Resume S2 E2/, 'an episode under way keeps Resume');
  } finally {
    await b.close();
  }
});

// Item 1: one affordance for every row, library or not, and the row itself as the target.
const rowAction = (key) => {
  const btn = document.querySelector(`#title-dialog [data-ep="${key}"] button[data-ep-action]`);
  return btn && { cls: btn.className, icon: btn.querySelector('use')?.getAttribute('href') };
};
test('area 5: a library episode and one that isn\'t carry the same ▶ (not a download icon beside "▶ Play" words)', { skip }, async () => {
  const seen = [];
  for (const avail of [NOTHING, MIDWAY]) {
    const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: avail } });
    try {
      await b.open(`#/title/series/${SHOW.id}`);
      await b.evaluate(() => { const s = document.querySelector('#title-dialog select[aria-label="Season"]'); s.value = '1'; s.dispatchEvent(new Event('change', { bubbles: true })); });
      seen.push(await b.waitFor(rowAction, { what: 'S1 E1\'s action' }, '1:1'));
    } finally {
      await b.close();
    }
  }
  assert.deepEqual(seen[0], seen[1], 'the same button for both');
  assert.deepEqual(seen[0], { cls: 'btn btn-secondary btn-sm', icon: '#i-play' });
});

test('area 5: a tap on a library episode\'s row, off its button, plays it', { skip }, async () => {
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: MIDWAY } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(rowAction, { what: 'S2 E2\'s action' }, '2:2');
    await b.click('#title-dialog [data-ep="2:2"] .episode-text h4');
    await b.waitFor(() => document.querySelector('#player-dialog').open, { what: 'the player (before: the row did nothing)' });
  } finally {
    await b.close();
  }
});

// The desk's BLOCKER on #363: a picked season kept steering Play after a play (next-episode broken). It steers only a
// show not started; Play's own next or Resume wins once anything was watched.
const pick = (season) => {
  const s = document.querySelector('#title-dialog select[aria-label="Season"]');
  s.value = String(season);
  s.dispatchEvent(new Event('change', { bubbles: true }));
};
for (const [name, episodes, watched, season, want] of [
  ['finished S2 E2 (its last), Season 2 picked', [ep(1, 1), ep(1, 2), ep(2, 1), ep(2, 2), ep(3, 1)], [2, 2], 2, 'Get & play S3 E1'],
  ['at S4 E3 (S4 E2 finished), Season 1 glanced at', [ep(1, 1), ep(1, 2), ep(4, 1), ep(4, 2), ep(4, 3)], [4, 2], 1, 'Get & play S4 E3'],
]) {
  test(`area 5 (the desk's BLOCKER): ${name}: Play keeps "${want}"`, { skip }, async () => {
    const show = { ...SHOW, episodes };
    const avail = { ...NOTHING, local: [{ media: media(70, ...watched), season: watched[0], episodes: [watched[1]], position: 3000, duration: 3000, played_at: now - 600 }] };
    const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: show, [`/api/entertainment/availability/series/${SHOW.id}`]: avail } });
    try {
      await b.open(`#/title/series/${SHOW.id}`);
      await b.waitFor((sel, w) => document.querySelector(sel)?.textContent.trim() === w, { what: want }, PRIMARY, want);
      await b.evaluate(pick, season);
      await new Promise((r) => setTimeout(r, 1000));
      assert.equal(await b.evaluate(primary, PRIMARY), want, `before: the picked season's first episode (lost the place)`);
    } finally {
      await b.close();
    }
  });
}

test('area 5 (the desk): a row on the NAS says "Ready" (one ▶ for all, so the words say what\'s here)', { skip }, async () => {
  const avail = { ...NOTHING, local: [{ media: media(71, 1, 2), season: 1, episodes: [2], position: 0, duration: 3000, played_at: null }] };
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: avail } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.evaluate(pick, 1);
    const state = await b.waitFor(() => document.querySelector('#title-dialog [data-ep="1:2"] .episode-state')?.textContent, { what: 'S1 E2\'s state' });
    assert.equal(state, 'Ready', 'before: nothing, so a row here looked like one that isn\'t');
  } finally {
    await b.close();
  }
});

test('area 5 (the desk): selecting a row\'s text doesn\'t start it', { skip }, async () => {
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: MIDWAY } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(rowAction, { what: 'S2 E2\'s action' }, '2:2');
    await b.evaluate(() => {
      const h4 = document.querySelector('#title-dialog [data-ep="2:2"] .episode-text h4');
      getSelection().selectAllChildren(h4);
      h4.click();
    });
    await new Promise((r) => setTimeout(r, 1000));
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog').open), false, 'before: a drag to copy the title played it');
  } finally {
    await b.close();
  }
});

// The desk's notes on #363 (d30-363-review.md), what b39b2918 left: the pick read catalog order, and Follow's
// aria-pressed promised a press turns it off (on, a press opens the follow sheet).
test('area 5 (the desk): a picked season\'s first episode in episode order, not the catalog\'s', { skip }, async () => {
  const show = { ...SHOW, episodes: [ep(1, 1), ep(2, 2), ep(2, 1)] };
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: show, [`/api/entertainment/availability/series/${SHOW.id}`]: NOTHING } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor((sel) => /S1 E1/.test(document.querySelector(sel)?.textContent ?? ''), { what: 'Play on S1 E1' }, PRIMARY);
    await b.evaluate(pick, 2);
    await b.waitFor((sel) => /S2 E/.test(document.querySelector(sel)?.textContent ?? ''), { what: 'Play on Season 2' }, PRIMARY);
    assert.equal(await b.evaluate(primary, PRIMARY), 'Get & play S2 E1', 'before: S2 E2, first in the catalog');
  } finally {
    await b.close();
  }
});

test('area 5 (the desk): Auto-get says when it\'s on, and isn\'t a pressed toggle', () => {
  const js = require('node:fs').readFileSync('app/static/app.js', 'utf8');
  const fn = js.slice(js.indexOf('function setFollowState('), js.indexOf('function followButton('));
  // Its name; on screen the ✓ (the words stay "Auto-get": "Auto-get on" wraps a phone's hero, tests/d28_ui_layout.cjs).
  assert.match(fn, /button\.ariaLabel = following \? "Auto-get: on" : "Auto-get new episodes";/, 'before: the same name on and off');
  assert.doesNotMatch(fn, /aria-pressed/, 'before: aria-pressed, though on a press opens the follow sheet');
});

test('area 5 (lead): a press on "Auto-get: on" opens the follow sheet, its first choice "Stop auto-get"; pressing it stops it, in its own words', { skip }, async () => {
  const deleted = [];
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: NOTHING,
    '/api/follows': [{ title_id: SHOW.id, title: SHOW.title, kind: 'series', quality: 'auto', backfill: false, followed_at: 1764720000 }],
    [`/api/follows/${SHOW.id}`]: (req) => (req.method === 'DELETE' ? (deleted.push(req.path), {}) : { following: true, follow: { backfill: false, wanted_from: '2025-12-03' } }) } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog .btn-follow')?.ariaLabel === 'Auto-get: on', { what: 'Auto-get on' });
    await b.click('#title-dialog .btn-follow');
    const first = await b.waitFor(() => document.querySelector('dialog[open] .follow-sheet button:not(.dialog-close)')?.textContent.trim(),
      { what: 'the follow sheet' });
    assert.equal(first, 'Stop auto-get', 'before: Quality first, and "Unfollow" last');
    // Round 12 (the desk's #369 follow-up: this case never pressed it): the press, its request and its words.
    await b.click('dialog[open] .follow-sheet .follow-stop');
    await b.waitFor(() => document.querySelector('#title-dialog .btn-follow')?.ariaLabel === 'Auto-get new episodes', { what: 'Auto-get off' });
    assert.deepEqual(deleted, [`/api/follows/${SHOW.id}`]);
    assert.equal(await b.evaluate(() => !!document.querySelector('dialog[open] .follow-sheet')), false, 'the sheet closed');
    const said = await b.waitFor(() => [...document.querySelectorAll('.toast')].map((t) => t.textContent).find((t) => /Test Show/.test(t)), { what: 'the toast' });
    assert.match(said, /^Auto-get is off for “Test Show”\./, 'before: "Stopped following “Test Show”."');
  } finally {
    await b.close();
  }
});
