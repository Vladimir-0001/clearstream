'use strict';
// UI Pass Batch A (2026-12-07): real Chrome render & behaviour tests covering live bugs 1-6, 8, 9.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d35_ui_pass_batch_a.cjs
// Fail-before on base: CS_STATIC_DIR=<base app/static> LANG=en_US.UTF-8 TZ=UTC node --test tests/d35_ui_pass_batch_a.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, reply, text, DEFAULTS } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const STATIC = process.env.CS_STATIC_DIR || path.join(__dirname, '..', 'app', 'static');
const DESKTOP = { viewport: { width: 1440, height: 900 }, mobile: false };
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };

const svg = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
const cspIndex = () => {
  const html = fs.readFileSync(path.join(STATIC, 'index.html'), 'utf8');
  return text(html.replace('<head>', '<head><meta http-equiv="Content-Security-Policy" content="style-src \'self\'">'), 'text/html');
};

const DRIVE = {
  id: 'tt0780504', kind: 'movie', title: 'Drive', year: '2011', rating: '7.8', runtime: '100 min',
  description: 'A mysterious stuntman gets in trouble.', poster: svg('#123'), backdrop: null,
  genres: ['Action', 'Drama'], cast: [], directors: [], country: '', episodes: [], trailer: null,
};
const BB = {
  id: 'tt0903747', kind: 'series', title: 'Breaking Bad', year: '2008', rating: '9.5', runtime: '49 min',
  description: 'A chemistry teacher turns to a new trade.', poster: svg('#342'), backdrop: null,
  genres: ['Crime', 'Drama'], cast: [], directors: [], country: '', trailer: null,
  episodes: [1, 2, 3, 4, 5, 6, 7].map((n) => ({
    season: 1, episode: n, title: `Episode ${n}`, released: `2008-01-0${n}`,
    overview: 'Walt and Jesse attempt to tie up loose ends across Albuquerque in this episode.',
  })).concat([{ season: 2, episode: 1, title: 'Seven Thirty-Seven', released: '2009-03-08', overview: 'Season 2.' }]),
};
const BB_AVAIL = {
  partial: false,
  local: [{ season: 1, episodes: [1], media: { id: 101, title: 'S01E01.mp4', kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1e9, rel_path: 'S01E01.mp4', has_poster: false, browser_playable: true } }],
  downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  summary: { seasons: 2, ready: 1, specials_ready: 0, missing: 7, downloading: 0, upcoming: 0, unknown: 0, total: 8, complete: false },
};
const DRIVE_AVAIL = {
  partial: false,
  local: [{ season: null, episodes: [], media: { id: 80282, title: 'Drive.2011.mp4', kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1e9, rel_path: 'Drive.2011.mp4', has_poster: false, browser_playable: true } }],
  downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
};

const barAlpha = () => {
  const bar = document.querySelector('#title-dialog .episode-toolbar');
  const m = /rgba?\(([^)]*)\)/.exec(getComputedStyle(bar).backgroundColor);
  if (!m) return 0;
  const parts = m[1].split(/[ ,/]+/).filter(Boolean);
  return parts.length > 3 ? Number(parts[3]) : 1;
};

// Bug 1: CSP style-src 'self' violations on Settings (member + admin) & working anti-CLS height reservation.
test('Bug 1: Settings triggers zero CSP style-src violations and keeps its anti-CLS room reserved', { skip }, async () => {
  for (const admin of [false, true]) {
    const b = await launch({
      ...DESKTOP,
      answers: {
        '/': cspIndex(),
        '/api/auth/session': { ...DEFAULTS['/api/auth/session'], admin },
        '/api/smart-get': { available: true, on: false, account: false, asked: false },
        '/api/admin/smart-get': { enabled: true, per_night: 3 },
        '/api/auth/devices': [],
        '/api/connectors': { items: [] },
        '/api/admin/health': { ok: true, parts: [] },
        '/api/admin/caretaker': { enabled: false, recent: [] },
      },
    });
    try {
      await b.send('Page.addScriptToEvaluateOnNewDocument', {
        source: `window.__csp = []; document.addEventListener('securitypolicyviolation', (e) => window.__csp.push(e.violatedDirective + ':' + e.blockedURI));`,
      });
      await b.open('#/settings');
      await b.waitFor(() => document.querySelector('#system-cards .settings-index'), { what: 'Settings rendered' });
      await b.waitFor(() => document.querySelector('#system-cards .smart-row input, #system-cards .smart-row p'), { what: 'smart.js loaded' });
      await b.waitFor(() => !document.querySelector('#system-cards [aria-busy="true"]'), { what: 'smart panels drawn' });
      // The room is reserved by layout since 2026-12-24 (docs/WEB-RED-REPAIRS.md "S10"): the shown text of the switch's
      // line shares one grid cell with a hidden copy of each version it may show. smart.js's stylesheet must apply under
      // this CSP, or the cell holds no room and the hidden copies show.
      const res = await b.evaluate(() => {
        const stack = document.querySelector('#system-cards .smart-row .smart-stack');
        const ghosts = stack ? [...stack.querySelectorAll(':scope > .smart-ghost')] : [];
        return {
          csp: window.__csp,
          display: stack ? getComputedStyle(stack).display : 'no .smart-stack',
          height: stack ? stack.getBoundingClientRect().height : 0,
          ghosts: ghosts.map((g) => ({ visibility: getComputedStyle(g).visibility, height: g.getBoundingClientRect().height })),
        };
      });
      assert.deepEqual(res.csp, [], `admin=${admin}: CSP violations fired: ${res.csp.join(', ')}`);
      assert.equal(res.display, 'grid', `admin=${admin}: the reserved room must actually apply`);
      assert.equal(res.ghosts.length, 2, `admin=${admin}: both versions of the line are kept`);
      for (const g of res.ghosts) {
        assert.equal(g.visibility, 'hidden', `admin=${admin}: a hidden copy shows`);
        assert.ok(g.height > 0, `admin=${admin}: a hidden copy holds no room (got ${g.height}px)`);
      }
      assert.ok(res.height >= Math.max(...res.ghosts.map((g) => g.height)),
        `admin=${admin}: the line is ${res.height}px, shorter than a version it may show`);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  }
});

// Bug 2: Mobile search typeahead — no duplicate MOVIES header & fallback TV SVG icon stays inside .suggest-thumb.
test('Bug 2: mobile search typeahead has unique group headers and unclipped TV fallback icon', { skip }, async () => {
  let resolveMovie;
  const moviePromise = new Promise((r) => { resolveMovie = r; });
  const localHit = {
    movie: [{ id: 'tt3890160', kind: 'movie', title: 'Baby Driver', year: '2017', poster: svg('#522'), match: 'prefix' }],
    series: [{ id: 'tt15573112', kind: 'series', title: 'Drive', year: '2020', poster: null, match: 'exact' }],
    library: [{ key: 'movie:tt0780504', kind: 'movie', name: 'Drive', year: '2011', ready: true, title: DRIVE }],
    ready: true,
  };
  const b = await launch({
    ...PHONE,
    answers: {
      '/api/entertainment/suggest': localHit,
      '/api/entertainment/catalog': (req) => {
        if (/kind=movie/.test(req.query)) return moviePromise;
        return { items: localHit.series, has_more: false, total: 1, total_exact: true, errors: [], corrected: null };
      },
      '/api/library': { items: [{ key: 'movie:tt0780504', kind: 'movie', name: 'Drive', year: '2011', files: [{ media: { id: 80282 } }], summary: {} }], total: 1, page: 1, page_size: 24 },
    },
  });
  try {
    await b.open('#/home');
    await b.evaluate(() => {
      const q = document.querySelector('#global-q');
      q.focus();
      q.value = 'drive';
      q.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await b.waitFor(() => document.querySelectorAll('#search-suggest .suggest-option').length >= 4, { what: 'local suggestions' });
    // Now late exact movie arrives after TV Shows is already shown.
    resolveMovie({
      items: [
        ...localHit.movie,
        { id: 'tt0116147', kind: 'movie', title: 'Drive', year: '1997', poster: svg('#225'), match: 'exact' },
      ],
      has_more: false, total: 2, total_exact: true, errors: [], corrected: null,
    });
    await b.waitFor(() => [...document.querySelectorAll('#search-suggest .suggest-option')].some((el) => el.textContent.includes('1997')), { what: 'late exact movie' });
    const check = await b.evaluate(() => {
      const heads = [...document.querySelectorAll('#search-suggest .suggest-head')].map((el) => el.textContent.trim()).filter((t) => !t.endsWith('Searching…'));
      const tvRow = [...document.querySelectorAll('#search-suggest .suggest-option')].find((el) => el.textContent.includes('2020'));
      const thumb = tvRow?.querySelector('.suggest-thumb');
      const icon = thumb?.querySelector('.icon');
      const tr = thumb?.getBoundingClientRect();
      const ir = icon?.getBoundingClientRect();
      return {
        heads,
        thumb: tr ? { l: tr.left, r: tr.right, t: tr.top, b: tr.bottom } : null,
        icon: ir ? { l: ir.left, r: ir.right, t: ir.top, b: ir.bottom } : null,
      };
    });
    assert.equal(new Set(check.heads).size, check.heads.length, `duplicate group header found: ${JSON.stringify(check.heads)}`);
    assert.ok(check.thumb && check.icon, 'TV placeholder thumb and icon exist');
    assert.ok(
      check.icon.l >= check.thumb.l - 0.5 && check.icon.r <= check.thumb.r + 0.5
        && check.icon.t >= check.thumb.t - 0.5 && check.icon.b <= check.thumb.b + 0.5,
      `TV fallback icon clipped outside .suggest-thumb: icon=${JSON.stringify(check.icon)} thumb=${JSON.stringify(check.thumb)}`,
    );
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// Bug 3: Desktop player Subtitles popover anchors cleanly to Subtitles trigger button, not ~800px away on the far right.
test('Bug 3: desktop player Subtitles popover anchors above Subtitles button', { skip }, async () => {
  const b = await launch({
    ...DESKTOP,
    answers: {
      [`/api/entertainment/title/movie/${DRIVE.id}`]: DRIVE,
      [`/api/entertainment/availability/movie/${DRIVE.id}`]: DRIVE_AVAIL,
      '/api/media/80282/health': { status: 'ok', subtitles: { languages: ['en'], forced: [], unknown: 0, pictures: 0 } },
      '/api/media/80282/playback-info': {
        mode: 'direct', reason: '', duration: 6000, audio: [{ index: 0, language: 'en', title: 'English' }],
        video: { codec: 'h264', width: 1920, height: 1080 }, convertible: true, trickplay: false,
        subtitle_streams: [{ codec_type: 'subtitle', codec_name: 'subrip', tags: { language: 'eng' } }],
      },
      '/api/media/80282/subtitles': [{ id: 'e0', language: 'en', forced: false, default: false, label: 'English' }],
      '/api/media/80282/stream': reply(204),
      '/api/media/80282/credits': { start: null },
      '/api/playback/80282': { position: 0, duration: 6000 },
      '/api/media/80282/display': { title: 'Drive', subtitle: '2011' },
    },
  });
  try {
    await b.open(`#/title/movie/${DRIVE.id}`);
    await b.waitFor(() => {
      const btn = document.querySelector('#title-dialog[open] .hero-actions .btn-primary');
      return btn && !btn.matches('.is-pending') && btn.textContent.trim() === 'Play';
    }, { what: 'Play button' });
    await b.click('#title-dialog[open] .hero-actions .btn-primary');
    await b.waitFor(() => {
      const btn = document.querySelector('#player-dialog[open] .player-action[aria-label^="Subtitles"]');
      return btn && !btn.hidden;
    }, { what: 'Subtitles button visible in player' });
    await b.evaluate(() => document.querySelector('#player-dialog[open] .player-action[aria-label^="Subtitles"]').click());
    await b.waitFor(() => {
      const menu = document.querySelector('#player-dialog[open] .player-menu[aria-label="Subtitles"]');
      return menu && !menu.hidden;
    }, { what: 'Subtitles menu open' });
    const geom = await b.evaluate(() => {
      const btn = document.querySelector('#player-dialog .player-action[aria-label^="Subtitles"]').getBoundingClientRect();
      const menu = document.querySelector('#player-dialog .player-menu[aria-label="Subtitles"]').getBoundingClientRect();
      return {
        btnCenter: Math.round(btn.left + btn.width / 2),
        menuCenter: Math.round(menu.left + menu.width / 2),
        menuLeft: Math.round(menu.left),
        menuRight: Math.round(menu.right),
        vw: innerWidth,
      };
    });
    const dist = Math.abs(geom.menuCenter - geom.btnCenter);
    assert.ok(dist <= 120, `Subtitles popover opened ${dist}px off-anchor (btn=${geom.btnCenter}, menu=${geom.menuCenter})`);
    assert.ok(geom.menuLeft >= 0 && geom.menuRight <= geom.vw, `Subtitles popover clipped outside viewport: ${JSON.stringify(geom)}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// Bug 4: Desktop search typeahead pins "See all results" as a sticky footer visible within the dropdown bounds.
test('Bug 4: desktop search typeahead pins See all results in view and flags scrollable overflow', { skip }, async () => {
  const movies = [1, 2, 3].map((n) => ({ id: `tt100000${n}`, kind: 'movie', title: `Drive Movie ${n}`, year: `${2010 + n}`, poster: svg('#336'), match: 'prefix' }));
  const shows = [1, 2, 3].map((n) => ({ id: `tt200000${n}`, kind: 'series', title: `Drive Show ${n}`, year: `${2015 + n}`, poster: svg('#633'), match: 'prefix' }));
  const lib = [1, 2].map((n) => ({
    key: `movie:tt300000${n}`, kind: 'movie', name: `Drive Owned ${n}`, year: `${2020 + n}`, ready: true,
    title: { id: `tt300000${n}`, kind: 'movie', title: `Drive Owned ${n}`, year: `${2020 + n}`, poster: svg('#363') },
  }));
  const b = await launch({
    ...DESKTOP,
    answers: {
      '/api/entertainment/suggest': { movie: movies, series: shows, library: lib, ready: true },
      '/api/entertainment/catalog': (req) => ({
        items: /kind=movie/.test(req.query) ? movies : shows,
        has_more: false, total: 3, total_exact: true, errors: [], corrected: null,
      }),
      '/api/library': { items: lib.map((x) => ({ ...x, files: [{ media: { id: 1 } }], summary: {} })), total: 2, page: 1, page_size: 24 },
    },
  });
  try {
    await b.open('#/home');
    await b.evaluate(() => {
      const q = document.querySelector('#global-q');
      q.focus();
      q.value = 'drive';
      q.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await b.waitFor(() => document.querySelectorAll('#search-suggest .suggest-option').length >= 7, { what: '8+ suggestions' });
    const geom = await b.evaluate(() => {
      const list = document.querySelector('#search-suggest');
      const all = list.querySelector('.suggest-all');
      const lr = list.getBoundingClientRect();
      const ar = all.getBoundingClientRect();
      return {
        pos: getComputedStyle(all).position,
        scrollable: list.classList.contains('is-scrollable'),
        overflows: list.scrollHeight > list.clientHeight + 1,
        listBottom: Math.round(lr.bottom),
        allTop: Math.round(ar.top),
        allBottom: Math.round(ar.bottom),
      };
    });
    assert.equal(geom.pos, 'sticky', 'See all results must be a sticky footer');
    assert.ok(geom.allBottom <= geom.listBottom + 1 && geom.allTop >= 0, `See all results pushed off-screen: ${JSON.stringify(geom)}`);
    if (geom.overflows) assert.equal(geom.scrollable, true, 'scrollable dropdown should expose .is-scrollable fade cue');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// Bug 5: Stale mobile My List toast is dismissed when entering playback or switching title sheets, and sits flush at bottom inside #title-dialog.
test('Bug 5: mobile My List toast dismisses on entering player or switching title sheets', { skip }, async () => {
  const saved = new Map([[DRIVE.id, { ...DRIVE, added_at: 1000 }]]);
  const b = await launch({
    ...PHONE,
    answers: {
      '/api/entertainment/watchlist': () => [...saved.values()],
      [`/api/entertainment/title/movie/${DRIVE.id}`]: DRIVE,
      [`/api/entertainment/availability/movie/${DRIVE.id}`]: DRIVE_AVAIL,
      [`/api/entertainment/watchlist/movie/${DRIVE.id}`]: (req) => {
        if (req.method === 'DELETE') saved.delete(DRIVE.id); else saved.set(DRIVE.id, { ...DRIVE, added_at: 2000 });
        return { ok: true };
      },
      [`/api/entertainment/title/series/${BB.id}`]: BB,
      [`/api/entertainment/availability/series/${BB.id}`]: BB_AVAIL,
      [`/api/follows/${BB.id}`]: { following: false },
      [`/api/smart-get/${BB.id}`]: { available: true, account: true, asked: true, on: false, line: '', note: '' },
      '/api/media/80282/health': { status: 'ok', subtitles: { languages: [], forced: [], unknown: 0, pictures: 0 } },
      '/api/media/80282/playback-info': { mode: 'direct', reason: '', duration: 6000, audio: [], video: { codec: 'h264', width: 1920, height: 1080 }, convertible: true, trickplay: false },
      '/api/media/80282/subtitles': [],
      '/api/media/80282/stream': reply(204),
      '/api/media/80282/credits': { start: null },
      '/api/playback/80282': { position: 0, duration: 6000 },
      '/api/media/80282/display': { title: 'Drive', subtitle: '2011' },
    },
  });
  try {
    await b.open('#/watchlist');
    await b.waitFor(() => document.body.dataset.auth === 'in' && document.querySelector('#view-watchlist .card'), { what: 'Drive card in My List' });
    await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    await b.click('#view-watchlist .card');
    await b.waitFor(() => document.querySelector('#title-dialog[open] button[data-watch]'), { what: 'Drive sheet' });
    await b.evaluate(() => document.querySelector('#title-dialog[open] button[data-watch]').click());
    await b.waitFor(() => /from My List/.test(document.querySelector('.toast')?.textContent ?? ''), { what: 'My List toast' });
    // Inside #title-dialog on mobile, the toast sits near the bottom (not 84px up above a hidden tabbar).
    const sheetGap = await b.evaluate(() => Math.round(innerHeight - document.querySelector('.toast').getBoundingClientRect().bottom));
    assert.ok(sheetGap <= 32, `toast inside full-screen title sheet floated ${sheetGap}px from bottom`);

    // Tap Play: stale My List toast must vanish when entering full-screen playback.
    await b.waitFor(() => {
      const btn = document.querySelector('#title-dialog[open] .hero-actions .btn-primary');
      return btn && !btn.matches('.is-pending') && btn.textContent.trim() === 'Play';
    }, { what: 'Play ready' });
    await b.click('#title-dialog[open] .hero-actions .btn-primary');
    await b.waitFor(() => document.querySelector('#player-dialog[open]'), { what: 'player open' });
    assert.equal(await b.evaluate(() => document.querySelectorAll('.toast').length), 0, 'stale My List toast persisted into video player');

    // Close player, trigger My List toast again, then open Breaking Bad: stale toast must vanish.
    await b.click('#player-dialog .player-back');
    await b.waitFor(() => !document.querySelector('#player-dialog[open]'), { what: 'player closed' });
    await b.evaluate(() => document.querySelector('#title-dialog[open] button[data-watch]').click());
    await b.waitFor(() => /to My List/.test(document.querySelector('.toast')?.textContent ?? ''), { what: 'second toast' });
    await b.evaluate((id) => { location.hash = `#/title/series/${id}`; }, BB.id);
    await b.waitFor(() => document.querySelector('#title-dialog[open] #title-dialog-heading')?.textContent === 'Breaking Bad', { what: 'Breaking Bad sheet' });
    assert.equal(await b.evaluate(() => document.querySelectorAll('.toast').length), 0, 'stale Drive toast persisted onto Breaking Bad sheet');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// Bug 6: Top-nav active highlight cleared on #/settings (desktop) + Mobile Settings TOC starts on first section at scroll=0.
test('Bug 6: Settings clears top-nav active highlight and Mobile TOC highlights Language & subtitles at scroll=0', { skip }, async () => {
  const answers = {
    '/api/auth/devices': [],
    '/api/smart-get': { available: true, on: false, account: false, asked: false },
  };
  const d = await launch({ ...DESKTOP, answers });
  try {
    await d.open('#/watchlist');
    await d.waitFor(() => document.body.dataset.auth === 'in' && document.querySelector('.primary-nav [data-nav="watchlist"]'), { what: 'My List nav' });
    await d.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    await d.click('.primary-nav [data-nav="watchlist"]');
    await d.evaluate(() => { location.hash = '#/settings'; });
    await d.waitFor(() => document.body.dataset.view === 'system', { what: 'Settings view' });
    const navState = await d.evaluate(() => ({
      current: [...document.querySelectorAll('[data-nav][aria-current]')].map((a) => a.dataset.nav),
      focusedNav: !!document.activeElement?.closest?.('.primary-nav'),
    }));
    assert.deepEqual(navState.current, [], 'no top-nav link should remain aria-current on Settings');
    assert.equal(navState.focusedNav, false, 'stale nav link must not keep focus after leaving My List');
    assert.deepEqual(await d.errors(), []);
  } finally {
    await d.close();
  }

  const m = await launch({ ...PHONE, answers });
  try {
    await m.open('#/settings');
    await m.waitFor(() => document.querySelector('#system-cards .settings-index button'), { what: 'Mobile Settings TOC' });
    const toc = await m.evaluate(() => {
      const btns = [...document.querySelectorAll('#system-cards .settings-index button')];
      const active = btns.filter((b) => b.getAttribute('aria-current') === 'true').map((b) => b.textContent.trim());
      const clearstream = btns.find((b) => b.textContent.trim() === 'Static');
      return {
        scrollY: window.scrollY,
        active,
        clearstreamCurrent: clearstream?.getAttribute('aria-current'),
        hoverGuarded: document.adoptedStyleSheets.some((s) => [...s.cssRules].some((r) => /hover:\s*hover/.test(r.cssText) && r.cssText.includes('.settings-index button:hover'))),
      };
    });
    assert.equal(toc.scrollY, 0);
    assert.deepEqual(toc.active, ['Language & subtitles'], `wrong active TOC section at scroll=0: ${JSON.stringify(toc.active)}`);
    assert.equal(toc.clearstreamCurrent, null, 'ABOUT -> Static must not be active at scroll=0');
    assert.equal(toc.hoverGuarded, true, '.settings-index button:hover must be inside @media (hover: hover) to prevent sticky mobile tap highlight');

    // Clicking the bottom-most section ("Clearstream") must keep it highlighted (no snap-back).
    await m.evaluate(async () => {
      const btn = [...document.querySelectorAll('#system-cards .settings-index button')].find((b) => b.textContent.trim() === 'Static');
      btn.click();
      window.dispatchEvent(new Event('scroll'));
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    });
    const afterBottom = await m.evaluate(() => [...document.querySelectorAll('#system-cards .settings-index button[aria-current="true"]')].map((b) => b.textContent.trim()));
    assert.deepEqual(afterBottom, ['Static'], `clicking Static snapped back: ${JSON.stringify(afterBottom)}`);

    // Navigating away from Settings hides #view-settings; scrolling Home must do zero TOC DOM queries on #system-cards.
    await m.evaluate(() => { location.hash = '#/home'; });
    await m.waitFor(() => document.body.dataset.view === 'home' && document.querySelector('#view-system').hidden, { what: 'left Settings for Home' });
    const hiddenScans = await m.evaluate(async () => {
      const root = document.querySelector('#system-cards');
      const orig = root.querySelectorAll.bind(root);
      let scans = 0;
      root.querySelectorAll = (sel) => { if (sel === '.panel-title') scans++; return orig(sel); };
      window.scrollTo(0, 240);
      window.dispatchEvent(new Event('scroll'));
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
      root.querySelectorAll = orig;
      return scans;
    });
    assert.equal(hiddenScans, 0, `Settings TOC scroll-spy ran ${hiddenScans} DOM scans while hidden on Home`);
    assert.deepEqual(await m.errors(), []);
  } finally {
    await m.close();
  }
});

// Bug 8: .episode-toolbar is transparent at scrollTop=0 and full-bleed seamless flush under .sheet-bar when .is-stuck.
test('Bug 8: episode-toolbar is transparent at rest and full-bleed seamless when stuck (desktop + mobile)', { skip }, async () => {
  for (const vp of [DESKTOP, PHONE]) {
    const b = await launch({
      ...vp,
      answers: {
        [`/api/entertainment/title/series/${BB.id}`]: BB,
        [`/api/entertainment/availability/series/${BB.id}`]: BB_AVAIL,
        [`/api/follows/${BB.id}`]: { following: false },
        [`/api/smart-get/${BB.id}`]: { available: true, account: true, asked: true, on: false, line: '', note: '' },
      },
    });
    try {
      await b.open(`#/title/series/${BB.id}`);
      await b.waitFor(() => document.querySelector('#title-dialog .episode-toolbar .season-completion')?.textContent, { what: 'episode toolbar' });
      const atRest = await b.evaluate(barAlpha);
      assert.equal(atRest, 0, `${vp.viewport.width}px: .episode-toolbar must be transparent at rest (got alpha=${atRest})`);

      await b.evaluate(async () => {
        const dlg = document.querySelector('#title-dialog'), bar = dlg.querySelector('.episode-toolbar');
        dlg.scrollTop = bar.offsetTop + 400;
        await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(r))));
      });
      await b.waitFor(() => document.querySelector('#title-dialog .episode-toolbar.is-stuck'), { what: 'toolbar stuck' });
      await b.waitFor(() => {
        const bar = document.querySelector('#title-dialog .episode-toolbar');
        const head = document.querySelector('#title-dialog .sheet-bar');
        const alpha = (el) => {
          const m = /rgba?\(([^)]*)\)/.exec(getComputedStyle(el).backgroundColor);
          if (!m) return 0;
          const parts = m[1].split(/[ ,/]+/).filter(Boolean);
          return parts.length > 3 ? Number(parts[3]) : 1;
        };
        return alpha(bar) >= 0.999 && alpha(head) >= 0.999;
      }, { what: 'stuck toolbar and sheet bar solid after transition' });
      const stuck = await b.evaluate(() => {
        const dlg = document.querySelector('#title-dialog');
        const head = dlg.querySelector('.sheet-bar');
        const bar = dlg.querySelector('.episode-toolbar');
        const dr = dlg.getBoundingClientRect(), hr = head.getBoundingClientRect(), br = bar.getBoundingClientRect();
        const borderL = parseFloat(getComputedStyle(dlg).borderLeftWidth) || 0;
        const innerLeft = dr.left + borderL;
        const innerRight = innerLeft + dlg.clientWidth;
        const alpha = (el) => {
          const m = /rgba?\(([^)]*)\)/.exec(getComputedStyle(el).backgroundColor);
          if (!m) return 0;
          const parts = m[1].split(/[ ,/]+/).filter(Boolean);
          return parts.length > 3 ? Number(parts[3]) : 1;
        };
        return {
          leftGap: Math.round(br.left - innerLeft),
          rightGap: Math.round(innerRight - br.right),
          seamGap: +(br.top - hr.bottom).toFixed(2),
          headAlpha: alpha(head),
          barAlpha: alpha(bar),
        };
      });
      assert.ok(Math.abs(stuck.leftGap) <= 2 && Math.abs(stuck.rightGap) <= 2, `${vp.viewport.width}px: stuck toolbar has side bleed gaps: ${JSON.stringify(stuck)}`);
      assert.ok(stuck.seamGap <= 0.5, `${vp.viewport.width}px: seam gap between sheet-bar and stuck toolbar: ${stuck.seamGap}px`);
      assert.ok(stuck.headAlpha >= 0.99, `scrolled sheet-bar must be opaque to prevent ghost text (alpha=${stuck.headAlpha})`);
      assert.ok(stuck.barAlpha >= 0.99, `stuck toolbar must be opaque (alpha=${stuck.barAlpha})`);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  }
});

// Bug 9a & 9b: Skip trickplay.json when trickplay:false, and never re-request dead search posters from typeahead -> search results.
test('Bug 9: player skips trickplay.json when disabled and search does not re-fetch failed typeahead posters', { skip }, async () => {
  const deadPoster = 'http://clearstream.test/static/nonexistent-poster-404.jpg';
  let posterHits = 0;
  let trickplayHits = 0;
  let healthHits = 0;
  let resolveAfterStart = null;
  const afterStartPromise = new Promise((r) => { resolveAfterStart = r; });
  const deadTitle = { id: 'tt0108754', kind: 'movie', title: 'Dead Poster Drive', year: '1994', poster: deadPoster, match: 'exact', genres: ['Action'] };
  const b = await launch({
    ...DESKTOP,
    answers: {
      // #1126: the player asks /health only for an administrator, and that ask is the start work's last (after the
      // scrub thumbnails' ask), so this test signs in as one. A member's player asks nothing after the thumbnails' ask
      // that would show the start work has run.
      '/api/auth/session': { ...DEFAULTS['/api/auth/session'], admin: true },
      // Day 38: a catalog poster is asked of the NAS's art route (the LAN only); its miss is the route's 404.
      '/api/entertainment/art': (req) => { if (req.query.includes('nonexistent-poster-404')) posterHits++; return reply(404); },
      [`/api/entertainment/title/movie/${DRIVE.id}`]: DRIVE,
      [`/api/entertainment/availability/movie/${DRIVE.id}`]: DRIVE_AVAIL,
      '/api/media/80282/health': () => {
        healthHits++;
        if (healthHits >= 1) resolveAfterStart?.();
        return { status: 'ok', subtitles: { languages: [], forced: [], unknown: 0, pictures: 0 } };
      },
      '/api/media/80282/playback-info': {
        mode: 'direct', reason: '', duration: 6000, audio: [], video: { codec: 'h264', width: 1920, height: 1080 },
        convertible: true, trickplay: false,
      },
      '/api/media/80282/trickplay.json': () => { trickplayHits++; return reply(404, { detail: 'Scrub thumbnails are switched off' }); },
      '/api/media/80282/subtitles': [],
      '/api/media/80282/stream': reply(204),
      '/api/media/80282/credits': { start: null },
      '/api/playback/80282': { position: 0, duration: 6000 },
      '/api/media/80282/display': { title: 'Drive', subtitle: '2011' },
      '/api/entertainment/suggest': { movie: [deadTitle], series: [], library: [], ready: true },
      '/api/entertainment/catalog': (req) => ({
        items: /kind=movie/.test(req.query) ? [deadTitle] : [],
        has_more: false, total: /kind=movie/.test(req.query) ? 1 : 0, total_exact: true, errors: [], corrected: null,
      }),
    },
  });
  try {
    // 9a: open player with trickplay:false -> trickplay.json must NOT be fetched.
    await b.open(`#/title/movie/${DRIVE.id}`);
    await b.waitFor(() => {
      const btn = document.querySelector('#title-dialog[open] .hero-actions .btn-primary');
      return btn && !btn.matches('.is-pending') && btn.textContent.trim() === 'Play';
    }, { what: 'Play ready' });
    await b.click('#title-dialog[open] .hero-actions .btn-primary');
    await b.waitFor(() => document.querySelector('#player-dialog[open] video'), { what: 'player open' });
    await b.evaluate(() => { document.querySelector('#player-dialog video').dispatchEvent(new Event('playing')); });
    // afterStart runs loadSubtitles, trickplay (if enabled), and /health in order; waiting for the post-play /health
    // hit + two frames proves afterStart ran without betting on wall-clock sleeps.
    // Bounded: a player that never asks /health (as for a member since #1126) fails here in 15 s with the reason,
    // instead of hanging the file until its 120 s limit.
    let limit;
    await Promise.race([afterStartPromise, new Promise((_, no) => { limit = setTimeout(() => no(new Error(
      'the player never asked /health after "playing", so its start work did not run (or this session is not an administrator)')), 15000); })])
      .finally(() => clearTimeout(limit));
    await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    assert.equal(trickplayHits, 0, 'player requested /trickplay.json despite info.trickplay === false');

    // 9b: typeahead hits a dead poster once; submitting to Search Results must NOT re-request the dead poster URL.
    await b.evaluate(() => {
      document.querySelector('#player-dialog')?.close();
      document.querySelector('#title-dialog')?.close();
      location.hash = '#/home';
    });
    await b.waitFor(() => !document.querySelector('#title-dialog[open]') && !document.querySelector('#player-dialog[open]'), { what: 'dialogs closed' });
    await b.evaluate(() => {
      const q = document.querySelector('#global-q');
      q.focus();
      q.value = 'dead poster drive';
      q.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await b.waitFor(() => document.querySelector('#search-suggest .suggest-option:not(.suggest-all) .suggest-thumb'), { what: 'typeahead fallback rendered after 404' });
    const hitsAfterTypeahead = posterHits;
    assert.ok(hitsAfterTypeahead >= 1, 'guard: typeahead probed the poster URL once');
    await b.click('#search-suggest .suggest-all');
    await b.waitFor(() => document.querySelector('#search-results .card .poster-fallback'), { what: 'search results fallback rendered' });
    await b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    assert.equal(posterHits, hitsAfterTypeahead, `Search Results re-requested already-dead poster (${posterHits} vs ${hitsAfterTypeahead})`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
