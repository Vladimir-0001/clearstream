'use strict';
// Round 10 area 2, step 2 (docs/UI.md "Round 10, area 2", "The fact line"). The hands-on audit: the sheet never said
// whether English subtitles exist, though Library health counts "33 without English subtitles". Now one line under
// Play: "English subtitles · 2 h · …", each part only when true. Subtitles only for a copy on the NAS, from its own
// check (GET /api/media/{id}/health); nothing for one that isn't here (the household's counts are the
// administrator's: docs/SECURITY.md).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_area2_factline.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const FILM = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: 'A test film.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [], episodes: [], runtime: '112 min' };
const MEDIA = { id: 42, title: 'Sandbox.Film.2024.1080p.mkv', rel_path: 'Films/Sandbox.Film.2024.1080p.mkv', kind: 'video',
  size: 2e9, browser_playable: true, mime: 'video/mp4' };
const OWNED = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const NOT_OWNED = { ...OWNED, local: [] };
const line = () => {
  const p = document.querySelector('#title-dialog[open] .play-hint');
  return p && !p.hidden ? p.textContent : '';
};
// Round 12 (UX pass 2 area 15: "103 min" in the meta row and "1 h 43 min" under Play): the running time is the meta
// row's alone, in the line's old format; the line under Play no longer says it.
const meta = () => document.querySelector('#title-dialog[open] .title-headline .meta-row')?.textContent ?? '';

for (const [name, avail, health, says, never] of [
  ['an owned film with English subtitles', OWNED, { status: 'ok', subtitles: { languages: ['en', 'es'], forced: [], unknown: 0, pictures: 0 } },
    /^English subtitles$/, null],
  ['an owned film without them', OWNED, { status: 'ok', subtitles: { languages: ['es'], forced: ['en'], unknown: 0, pictures: 1 } },
    /^No English subtitles yet$/, null],
  ['an owned film not checked yet', OWNED, { status: 'unchecked' }, /^$/, /subtitles/],
  ['a film that isn\'t here', NOT_OWNED, null, /^Plays while it downloads\.$/, /subtitles/],
]) {
  test(`area 2 fact line: ${name}`, { skip }, async () => {
    const asked = [];
    const b = await launch({ answers: {
      [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
      [`/api/entertainment/availability/movie/${FILM.id}`]: avail,
      [`/api/media/${MEDIA.id}/health`]: (req) => { asked.push(req.path); return health; },
    } });
    try {
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor((m) => document.querySelector(m)?.textContent.includes('1 h 52 min'), { what: 'the meta row' },
        '#title-dialog[open] .title-headline .meta-row');
      if (health?.status === 'unchecked') { // its answer is in (the line stays empty: nothing to wait for on screen)
        await b.waitFor(() => performance.getEntriesByType('resource').some((e) => e.name.includes('/health') && e.responseEnd > 0), { what: 'the health answer' });
        await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      }
      await b.waitFor((re) => new RegExp(re).test((() => {
        const p = document.querySelector('#title-dialog[open] .play-hint');
        return p && !p.hidden ? p.textContent : '';
      })()), { what: `the fact line ${says}` }, says.source);
      const text = await b.evaluate(line);
      assert.match(text, says, 'before: no subtitles fact, then "… · 1 h 52 min" under Play');
      if (never) assert.doesNotMatch(text, never);
      // The running time once on the sheet: "1 h 52 min" in the meta row (before: "112 min" there too).
      assert.equal(await b.evaluate(() => (document.querySelector('#title-dialog[open]').textContent.match(/1 h 52 min|112 min/g) ?? []).join()), '1 h 52 min');
      // The privacy rule: a title that isn't here asks no file's health.
      if (avail === NOT_OWNED) assert.deepEqual(asked, []);
    } finally {
      await b.close();
    }
  });
}

// The desk's review of #356 (items 1, 2, 3, 5): a subtitles answer that comes before the title's details still lands
// (it redraws the line of the newest render, not a dead one), it is asked exactly once, and it never rebuilds Play's
// button (a finger-down on the old one and up on a new one was a lost tap). Opened from a search result card, so the
// sheet starts on the card's preview (which asks the health); its details arrive at 0.8 s, the health answer at 2 s.
test('area 2 fact line: subtitles asked once by the preview and answered after the details, still said; the newest line gets it', { skip }, async () => {
  const asked = [];
  const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
  const b = await launch({ answers: {
    [`/api/entertainment/title/movie/${FILM.id}`]: later(800, FILM),
    [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
    [`/api/media/${MEDIA.id}/health`]: (req) => { asked.push(req.path); return new Promise((r) => setTimeout(() => r({ status: 'ok', subtitles: { languages: ['en'], forced: [], unknown: 0, pictures: 0 } }), 2000)); },
    '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [{ ...FILM, runtime: undefined }] : [], has_more: false,
      total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
  } });
  try {
    await b.open('#/search?q=sandbox');
    await b.click('#search-results .search-group .card:not(.is-skeleton)');
    await b.waitFor(() => /English subtitles/.test(document.querySelector('#title-dialog[open] .play-hint')?.textContent ?? ''),
      { what: 'the subtitles words with the details (before: "1 h 52 min" alone, the answer had redrawn the preview\'s dead line)' });
    assert.match(await b.evaluate(line), /^English subtitles$/);
    assert.deepEqual(asked, [`/api/media/${MEDIA.id}/health`], 'asked exactly once');
  } finally {
    await b.close();
  }
});

test('area 2 fact line: a late subtitles answer redraws the line only, never Play\'s button (a tap across it was lost)', { skip }, async () => {
  const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
  const b = await launch({ answers: {
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
    [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
    [`/api/media/${MEDIA.id}/health`]: later(2000, { status: 'ok', subtitles: { languages: ['en'], forced: [], unknown: 0, pictures: 0 } }),
  } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => /1 h 52 min/.test(document.querySelector('#title-dialog[open] .title-headline .meta-row')?.textContent)
      && document.querySelector('#title-dialog[open] .play-hint')?.hidden, { what: 'the details, the line before the subtitles answer (empty)' });
    await b.evaluate(() => { window.playBtn = document.querySelector('#title-dialog .hero-actions .btn-primary'); });
    await b.waitFor(() => /English subtitles/.test(document.querySelector('#title-dialog[open] .play-hint')?.textContent ?? ''), { what: 'the subtitles words' });
    assert.equal(await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary') === window.playBtn || 'rebuilt'), true,
      'before: renderPrimary() rebuilt Play (and its warm-ups) a round trip after the library answered');
  } finally {
    await b.close();
  }
});

test('area 2 / round 12: the running time from "112 min", "1h 50min", "2h" or "PT1H50M", in the meta row only; out of range or unknown says nothing', { skip }, async () => {
  for (const [runtime, want] of [['1h 50min', '20241 h 50 minMovie'], ['PT1H50M', '20241 h 50 minMovie'], ['2h', '20242 hMovie'],
    ['112 min', '20241 h 52 minMovie'], ['5 min', '2024Movie'], ['about two hours', '2024Movie']]) {
    const b = await launch({ answers: {
      [`/api/entertainment/title/movie/${FILM.id}`]: { ...FILM, runtime },
      [`/api/entertainment/availability/movie/${FILM.id}`]: NOT_OWNED,
    } });
    try {
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor(() => /Plays while it downloads/.test(document.querySelector('#title-dialog[open] .play-hint')?.textContent ?? ''), { what: 'the line' });
      assert.equal(await b.evaluate(line), 'Plays while it downloads.', `${runtime}: before, "${want.slice(4, -5)} · " first`);
      assert.equal(await b.evaluate(meta), want, `${runtime}: before, the meta row said it as it came ("PT1H50M", "about two hours")`);
    } finally {
      await b.close();
    }
  }
});

// The lead: a press begun before the subtitles answer and ended after it is one press, and keyboard focus stays on Play.
test('area 2 fact line: a press across the subtitles answer plays once; focus stays on Play', { skip }, async () => {
  const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
  const b = await launch({ answers: {
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
    [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
    [`/api/media/${MEDIA.id}/health`]: later(2000, { status: 'ok', subtitles: { languages: ['en'], forced: [], unknown: 0, pictures: 0 } }),
  } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    // Round 12 (the desk): pressed once the library has answered (Play's final words) and the sheet's opening has ended,
    // as before round 12, when the line's "1 h 52 min" said so; a press across the words' change is d31_r12_ui.cjs's.
    await b.waitFor(() => {
      const play = document.querySelector('#title-dialog[open] .hero-actions .btn-primary');
      return play && !play.matches('.is-pending') && play.textContent.trim() === 'Play' && document.querySelector('#title-dialog .play-hint').hidden
        && !document.querySelector('#title-dialog').getAnimations({ subtree: true }).some((a) => a.playState === 'running' && a.effect.getComputedTiming().iterations !== Infinity);
    }, { what: 'Play, before the subtitles answer' });
    // Its layout box: the slot that holds it (a held press scales the button itself, `:active`).
    const box = () => JSON.stringify(document.querySelector('#title-dialog .hero-actions .btn-primary').parentElement.getBoundingClientRect());
    const before = await b.evaluate(box);
    const at = await b.evaluate(() => {
      window.playerOpens = 0;
      new MutationObserver(() => { if (document.querySelector('#player-dialog').open) window.playerOpens += 1; })
        .observe(document.querySelector('#player-dialog'), { attributes: true, attributeFilter: ['open'] });
      const play = document.querySelector('#title-dialog .hero-actions .btn-primary');
      play.focus();
      const r = play.getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    });
    await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', ...at, button: 'left', clickCount: 1 });
    await b.waitFor(() => /English subtitles/.test(document.querySelector('#title-dialog[open] .play-hint')?.textContent ?? ''), { what: 'the subtitles answer' });
    assert.equal(await b.evaluate(() => document.activeElement === document.querySelector('#title-dialog .hero-actions .btn-primary')), true,
      'focus still on Play (before: the button was rebuilt and focus fell to the page)');
    assert.equal(await b.evaluate(box), before, 'Play\'s box doesn\'t move across the subtitles answer');
    await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...at, button: 'left', clickCount: 1 });
    await b.waitFor(() => window.playerOpens > 0, { what: 'the player (before: down on the old button, up on the new one: no press)' });
    await new Promise((r) => setTimeout(r, 1500));
    assert.equal(await b.evaluate(() => window.playerOpens), 1, 'exactly one press');
  } finally {
    await b.close();
  }
});
