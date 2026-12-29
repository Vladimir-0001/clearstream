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
const caps = () => [...document.querySelectorAll('#title-dialog[open] .media-caps:not([hidden]) .cap-chip')].map((n) => n.textContent.trim()).join(' · ');
// Round 12 + Day 35 B2/C3: compact running time in the meta row alone ("1h 52m"); truthful probed capability chips
// (.media-caps) derived strictly from /playback-info + /subtitles for an owned copy, never for unowned titles.
const meta = () => document.querySelector('#title-dialog[open] .title-headline .meta-row')?.textContent ?? '';
const PROBE_OK = { direct: true, duration: 6720, video: { width: 1920, height: 1080, codec: 'h264' }, audio: [{ index: 0, language: 'eng', channels: 2, label: 'English · Stereo' }] };

for (const [name, avail, probe, subs, wantCaps, wantLine, never] of [
  ['an owned film with probed English subtitles', OWNED, PROBE_OK, [{ id: 's0', language: 'en', label: 'English' }, { id: 's1', language: 'es', label: 'Spanish' }],
    /1080p · Stereo · CC \(EN, ES\)/, /^$/, null],
  ['an owned film with only non-English subtitles', OWNED, PROBE_OK, [{ id: 's0', language: 'es', label: 'Spanish' }],
    /1080p · Stereo · CC \(ES\)/, /^$/, /EN/],
  ['an owned film with empty probe data', OWNED, {}, [],
    /^$/, /^$/, /CC/],
  ['a film that isn\'t here', NOT_OWNED, null, null,
    /^$/, /^$/, /CC|subtitles/], // #309 (fewer words): "Plays while it downloads." is Get & play's tooltip, not a line
]) {
  test(`area 2 fact line & C3 capability strip: ${name}`, { skip }, async () => {
    const asked = [];
    const b = await launch({ answers: {
      [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
      [`/api/entertainment/availability/movie/${FILM.id}`]: avail,
      [`/api/media/${MEDIA.id}/playback-info`]: (req) => { asked.push(req.path); return probe; },
      [`/api/media/${MEDIA.id}/subtitles`]: (req) => { asked.push(req.path); return subs; },
    } });
    try {
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor((m) => document.querySelector(m)?.textContent.includes('1h 52m'), { what: 'the meta row' },
        '#title-dialog[open] .title-headline .meta-row');
      if (avail === OWNED && !wantCaps.test('')) {
        await b.waitFor((re) => new RegExp(re).test([...document.querySelectorAll('#title-dialog[open] .media-caps:not([hidden]) .cap-chip')].map((n) => n.textContent.trim()).join(' · ')),
          { what: `probed capability strip ${wantCaps}` }, wantCaps.source);
      } else if (avail === OWNED) {
        await b.waitFor(() => performance.getEntriesByType('resource').some((e) => e.name.includes('/subtitles') && e.responseEnd > 0), { what: 'the subtitles probe' });
        await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      }
      await b.waitFor((re) => new RegExp(re).test((() => {
        const p = document.querySelector('#title-dialog[open] .play-hint');
        return p && !p.hidden ? p.textContent : '';
      })()), { what: `the fact line ${wantLine}` }, wantLine.source);
      const capText = await b.evaluate(caps);
      const text = await b.evaluate(line);
      assert.match(capText, wantCaps);
      assert.match(text, wantLine);
      if (never) { assert.doesNotMatch(capText, never); assert.doesNotMatch(text, never); }
      // The running time once on the sheet: compact "1h 52m" in the meta row.
      assert.equal(await b.evaluate(() => (document.querySelector('#title-dialog[open]').textContent.match(/1h 52m|112 min/g) ?? []).join()), '1h 52m');
      // The privacy rule: a title that isn't here never probes any file.
      if (avail === NOT_OWNED) assert.deepEqual(asked, []);
    } finally {
      await b.close();
    }
  });
}

// The desk's review of #356 (items 1, 2, 3, 5): a probe answer that comes before the title's details still lands
// (it redraws the capability strip of the newest render, not a dead one), it is asked once, and it never rebuilds Play's
// button (a finger-down on the old one and up on a new one was a lost tap).
test('area 2 fact line: capability probe asked once by the preview and answered after the details still lands on the newest render', { skip }, async () => {
  const asked = [];
  const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
  const b = await launch({ answers: {
    [`/api/entertainment/title/movie/${FILM.id}`]: later(800, FILM),
    [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
    [`/api/media/${MEDIA.id}/playback-info`]: (req) => { asked.push(req.path); return new Promise((r) => setTimeout(() => r(PROBE_OK), 1200)); },
    [`/api/media/${MEDIA.id}/subtitles`]: (req) => { asked.push(req.path); return new Promise((r) => setTimeout(() => r([{ id: 's0', language: 'en', label: 'English' }]), 1200)); },
    '/api/entertainment/catalog': (req) => ({ items: /kind=movie/.test(req.query) ? [{ ...FILM, runtime: undefined }] : [], has_more: false,
      total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null }),
    '/api/entertainment/suggest': { movie: [], series: [], library: [], ready: true },
  } });
  try {
    await b.open('#/search?q=sandbox');
    await b.click('#search-results .search-group .card:not(.is-skeleton)');
    await b.waitFor(() => /CC \(EN\)/.test([...document.querySelectorAll('#title-dialog[open] .media-caps:not([hidden]) .cap-chip')].map((n) => n.textContent.trim()).join(' · ')),
      { what: 'probed capability strip after details arrive' });
    assert.match(await b.evaluate(caps), /1080p · Stereo · CC \(EN\)/);
    assert.deepEqual(asked.sort(), [`/api/media/${MEDIA.id}/playback-info`, `/api/media/${MEDIA.id}/subtitles`], 'each probe endpoint asked once');
  } finally {
    await b.close();
  }
});

test('area 2 fact line: a late capability answer redraws the strip only, never Play\'s button (a tap across it was lost)', { skip }, async () => {
  const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
  const b = await launch({ answers: {
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
    [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
    [`/api/media/${MEDIA.id}/playback-info`]: later(1500, PROBE_OK),
    [`/api/media/${MEDIA.id}/subtitles`]: later(1500, [{ id: 's0', language: 'en', label: 'English' }]),
  } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => /1h 52m/.test(document.querySelector('#title-dialog[open] .title-headline .meta-row')?.textContent)
      && document.querySelector('#title-dialog[open] .media-caps')?.hidden, { what: 'the details, before the probe answer' });
    await b.evaluate(() => { window.playBtn = document.querySelector('#title-dialog .hero-actions .btn-primary'); });
    await b.waitFor(() => /CC \(EN\)/.test([...document.querySelectorAll('#title-dialog[open] .media-caps:not([hidden]) .cap-chip')].map((n) => n.textContent.trim()).join(' · ')), { what: 'the capability strip' });
    assert.equal(await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary') === window.playBtn || 'rebuilt'), true,
      'before: renderPrimary() rebuilt Play (and its warm-ups) a round trip after the library answered');
  } finally {
    await b.close();
  }
});

test('area 2 / round 12 / Batch B2: compact running time from "112 min", "1h 50min", "2h" or "PT1H50M", in the meta row only; out of range or unknown says nothing', { skip }, async () => {
  for (const [runtime, want] of [['1h 50min', '20241h 50mMovie'], ['PT1H50M', '20241h 50mMovie'], ['2h', '20242hMovie'],
    ['112 min', '20241h 52mMovie'], ['5 min', '2024Movie'], ['about two hours', '2024Movie']]) {
    const b = await launch({ answers: {
      [`/api/entertainment/title/movie/${FILM.id}`]: { ...FILM, runtime },
      [`/api/entertainment/availability/movie/${FILM.id}`]: NOT_OWNED,
    } });
    try {
      await b.open(`#/title/movie/${FILM.id}`);
      await b.waitFor(() => /^Get & play/.test(document.querySelector('#title-dialog[open] .hero-actions .btn-primary')?.textContent.trim() ?? ''), { what: 'Get & play' });
      assert.equal(await b.evaluate(line), '', `${runtime}: before, "${want.slice(4, -5)} · " first in the line; #309: no line at all`);
      assert.equal(await b.evaluate(meta), want, `${runtime}: before, the meta row said it as it came ("PT1H50M", "about two hours")`);
    } finally {
      await b.close();
    }
  }
});

// The lead: a press begun before the probe answer and ended after it is one press, and keyboard focus stays on Play.
test('area 2 fact line: a press across the capability answer plays once; focus stays on Play', { skip }, async () => {
  const later = (ms, body) => () => new Promise((r) => setTimeout(() => r(body), ms));
  const b = await launch({ answers: {
    [`/api/entertainment/title/movie/${FILM.id}`]: FILM,
    [`/api/entertainment/availability/movie/${FILM.id}`]: OWNED,
    [`/api/media/${MEDIA.id}/playback-info`]: later(1500, PROBE_OK),
    [`/api/media/${MEDIA.id}/subtitles`]: later(1500, [{ id: 's0', language: 'en', label: 'English' }]),
  } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => {
      const play = document.querySelector('#title-dialog[open] .hero-actions .btn-primary');
      return play && !play.matches('.is-pending') && play.textContent.trim() === 'Play' && document.querySelector('#title-dialog .media-caps').hidden
        && !document.querySelector('#title-dialog').getAnimations({ subtree: true }).some((a) => a.playState === 'running' && a.effect.getComputedTiming().iterations !== Infinity);
    }, { what: 'Play, before the capability answer' });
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
    await b.waitFor(() => /CC \(EN\)/.test([...document.querySelectorAll('#title-dialog[open] .media-caps:not([hidden]) .cap-chip')].map((n) => n.textContent.trim()).join(' · ')), { what: 'the capability answer' });
    assert.equal(await b.evaluate(() => document.activeElement === document.querySelector('#title-dialog .hero-actions .btn-primary')), true,
      'focus still on Play (before: the button was rebuilt and focus fell to the page)');
    assert.equal(await b.evaluate(box), before, 'Play\'s box doesn\'t move across the capability answer');
    await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...at, button: 'left', clickCount: 1 });
    await b.waitFor(() => window.playerOpens > 0, { what: 'the player (before: down on the old button, up on the new one: no press)' });
    await new Promise((r) => setTimeout(r, 1500));
    assert.equal(await b.evaluate(() => window.playerOpens), 1, 'exactly one press');
  } finally {
    await b.close();
  }
});
