'use strict';
// Round 10 area 2 (docs/UI.md "Round 10, area 2: the title sheet's first frame is final"). The hands-on audit: opening a
// title said "Checking your library…" while Play's place was a small shimmer; then the real button arrived and the row
// moved. Now Play's own button is there from the first frame at its own size, and no frame says "Checking".
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_area2_sheet.cjs
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0369339';
const TITLE = { id: ID, kind: 'movie', title: 'Collateral', year: '2004', description: 'A cab driver.', poster: null,
  backdrop: null, rating: '', runtime: '120 min', genres: [], cast: [], directors: [], country: '', popularity: 5,
  adult: false, trailer: null, episodes: [], disambiguator: null };
// The library answers late, as a busy NAS does (the audit measured ~100 ms on a desktop; a phone on 4G, more).
const slow = () => new Promise((r) => setTimeout(() => r({ local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0 }), 1500));
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';
const look = (sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return { box: [r.x, r.y, r.width, r.height].map(Math.round).join(' '), words: el.textContent.trim(), pending: el.classList.contains('is-pending'),
    checking: /Checking your library/.test(document.querySelector('#title-dialog').textContent) };
};

for (const [name, viewport, mobile] of [['a phone', { width: 390, height: 844 }, true], ['a laptop', { width: 1280, height: 800 }, false]]) {
  test(`area 2 on ${name}: Play is there from the first frame, at its own size, and never says "Checking"`, { skip }, async () => {
    const b = await launch({ answers: { [`/api/entertainment/title/movie/${ID}`]: TITLE, [`/api/entertainment/availability/movie/${ID}`]: slow }, viewport, mobile });
    try {
      await b.open(`#/title/movie/${ID}`);
      await b.waitFor(look, { what: 'the primary' }, PRIMARY);
      // Once the sheet's own opening animation is over (its scale and rise), well before the library's answer. Polled
      // (the CI timing lint bans sub-second sleeps); the shimmer under Play runs forever and isn't waited for.
      await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity),
        { what: 'the sheet settled' });
      const first = await b.evaluate(look, PRIMARY);
      assert.equal(first.pending, true, 'the library has not answered yet');
      assert.equal(first.words, 'Get & play', 'its likely words (before: a 132 px shimmer, no button)');
      assert.equal(first.checking, false, 'no "Checking your library…"');
      const last = await b.waitFor((sel) => { const x = document.querySelector(sel); return x && !x.classList.contains('is-pending') && x; }, { what: 'the answer' }, PRIMARY)
        .then(() => b.evaluate(look, PRIMARY));
      assert.equal(last.words, 'Get & play');
      assert.equal(last.box, first.box, 'the button did not move or change size when the answer arrived');
      assert.equal(last.checking, false);
    } finally {
      await b.close();
    }
  });
}

const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0 };
const copy = (n) => ({ title: `Collateral.2004.1080p.${n}`, torrent_url: `https://t/${n}`, availability: { level: 'fast' }, play_rank: n, size: 1e9 });
const aside = () => document.querySelector('#title-dialog[open] .title-aside')?.textContent ?? '';
for (const [name, releases, says] of [
  ['no sources connected', { complete: true, sources: 0, choices: [], errors: [] }, null],
  ['sources, but no copy', { complete: true, sources: 2, choices: [], errors: [] }, null],
  // The desk's review: Play's own copy isn't an "other" version; one copy is no choice.
  ['one copy', { complete: true, sources: 2, choices: [{ release: copy(1), alternates: [] }], errors: [] }, null],
  ['two copies', { complete: true, sources: 2, choices: [{ release: copy(1), alternates: [copy(2)] }], errors: [] }, 'Other versions (1)'],
]) {
  test(`area 2: Availability with ${name} ${says ? `offers "${says}"` : 'offers no chooser'}`, { skip }, async () => {
    const b = await launch({ answers: { [`/api/entertainment/title/movie/${ID}`]: TITLE, [`/api/entertainment/availability/movie/${ID}`]: NOTHING,
      [`/api/entertainment/releases/movie/${ID}`]: releases } });
    try {
      await b.open(`#/title/movie/${ID}`);
      await b.waitFor((sel) => { const x = document.querySelector(sel); return x && !x.classList.contains('is-pending'); }, { what: 'the answer' }, PRIMARY);
      // The release lookup is in once Play's line under it says so (or its button is what the lookup found).
      await new Promise((r) => setTimeout(r, 1200));
      const text = await b.evaluate(aside);
      if (says) assert.match(text, new RegExp(says.replace(/[()]/g, '\\$&')));
      else assert.doesNotMatch(text, /Choose a version|Other versions/, 'before: "Choose a version" opened an empty chooser');
    } finally {
      await b.close();
    }
  });
}

// The desk's review of #353 (BLOCKER, MAJOR): a real tap (pointerdown and all) on the waiting button, while both the
// library and the title's details are still on their way, plays the film exactly once. Before: the tap's pointerdown
// counted as "the viewer is busy here", so the details never loaded and the kept press never fired; and a kept press
// could fire again after a manual one.
const MEDIA = { id: 42, title: 'Collateral.2004.1080p.mkv', rel_path: 'Films/Collateral.2004.1080p.mkv', kind: 'video', size: 2e9,
  browser_playable: true, mime: 'video/mp4' };
const OWNED = { local: [{ media: MEDIA, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [],
  downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
for (const [name, viewport, mobile] of [['a phone', { width: 390, height: 844 }, true], ['a laptop', { width: 1280, height: 800 }, false]]) {
  test(`area 2 on ${name}: a real tap on the waiting button plays the film exactly once`, { skip }, async () => {
    // From a search result card, as the owner does: the sheet opens on the card's preview while its details load (a
    // link to the title waits for them first, so it never had the gap).
    const b = await launch({ answers: { [`/api/entertainment/title/movie/${ID}`]: later(4000, TITLE),
      [`/api/entertainment/availability/movie/${ID}`]: later(2500, OWNED),
      '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [{ ...TITLE, runtime: undefined }] : [], has_more: false,
        total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
      '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true } }, viewport, mobile });
    try {
      await b.open('#/search?q=collateral');
      await b.click('#search-results .search-group .card:not(.is-skeleton)');
      await b.evaluate(() => {
        window.playerOpens = 0;
        new MutationObserver(() => { if (document.querySelector('#player-dialog').open) window.playerOpens += 1; })
          .observe(document.querySelector('#player-dialog'), { attributes: true, attributeFilter: ['open'] });
      });
      await b.waitFor((sel) => document.querySelector(sel)?.classList.contains('is-pending'), { what: 'the waiting button' }, PRIMARY);
      await b.click(`${PRIMARY}.is-pending`); // a real pointer press and release at its centre
      const tapped = await b.evaluate((sel) => document.querySelector(sel)?.classList.contains('is-pending'), PRIMARY);
      assert.equal(tapped, true, 'the tap landed while the button was still waiting (else this test checks nothing)');
      const shown = await b.evaluate((sel) => document.querySelector(sel)?.getAttribute('aria-busy'), PRIMARY);
      await b.waitFor(() => window.playerOpens > 0, { what: 'the player (before: the kept press never fired)', timeout: 15000 });
      // Long enough for a late answer or a second render to press again, as the kept press did before.
      await new Promise((r) => setTimeout(r, 3000));
      assert.equal(await b.evaluate(() => window.playerOpens), 1, 'exactly one press');
      assert.equal(shown, 'true', 'the waiting button showed it was pressed');
    } finally {
      await b.close();
    }
  });
}
