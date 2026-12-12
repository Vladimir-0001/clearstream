'use strict';
// UI round 12 (docs/UI.md "Round 12"): UX pass 2 areas 15-18 (~/.local/state/clearstream/ux-audit/20261203-pass2/,
// private). The real web app in headless Chrome (tests/sheet_browser.js), every API answered here. Each test fails on
// the round's base (5b6ef99e) and passes here, except those named "guard".
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_r12_ui.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ME = { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false };
const SHOW = { id: 'tt0000050', kind: 'series', title: 'Test Show', year: '2020', description: 'A show.', poster: null, backdrop: null,
  rating: '', runtime: '50 min', genres: [], cast: [], directors: [], episodes: [] };
const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0, version: 'v1', episodes: [], summary: null };

// ---------------------------------------------------------------- area 15: words that agree

test('area 15: no user-facing "Follow" left in app.js, settings.js or system.js (the button says "Auto-get")', () => {
  for (const file of ['app/static/app.js', 'app/static/settings.js', 'app/static/system.js', 'app/static/completion.js']) { // day 37: Settings' page; Get missing episodes
    // Code only: whole-line comments and " // " tails go first (they quote the old words on purpose).
    const code = fs.readFileSync(file, 'utf8').split('\n').map((l) => l.replace(/^\s*\/\/.*$/, '').replace(/\s\/\/\s.*$/, '')).join('\n');
    const strings = code.match(/(["`])(?:(?!\1)[^\\\n]|\\.)*\1/g) ?? [];
    const said = strings.filter((s) => /\b(?:Follow|Following|Followed|Unfollow)\b/.test(s));
    assert.deepEqual(said, [], `${file}: before: "Follow “…”?", "Following “…”.", "Stopped following …", "Choose Follow on a show."`);
  }
});

test('area 15: turning Auto-get on asks and answers in its own words', { skip }, async () => {
  const put = [];
  const b = await launch({ answers: { [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: NOTHING,
    [`/api/follows/${SHOW.id}`]: (req) => (req.method === 'PUT' ? (put.push(req.body), { title_id: SHOW.id, title: SHOW.title, quality: '1080', backfill: false, followed_at: 1764720000 })
      : { following: false }) } });
  try {
    await b.open(`#/title/series/${SHOW.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog .btn-follow')?.ariaLabel === 'Auto-get new episodes', { what: 'Auto-get off' });
    await b.click('#title-dialog .btn-follow');
    const asked = await b.waitFor(() => {
      const d = document.querySelector('dialog.modal[open] form');
      return d && { h: d.querySelector('h2').textContent, ok: d.querySelector('.btn-primary').textContent.trim() };
    }, { what: 'the rights question' });
    assert.deepEqual(asked, { h: 'Auto-get “Test Show”?', ok: 'Auto-get' }, 'before: "Follow “Test Show”?" and "Follow"');
    await b.click('dialog.modal[open] .btn-primary');
    const said = await b.waitFor(() => [...document.querySelectorAll('.toast')].map((t) => t.textContent).find((t) => /Test Show/.test(t)), { what: 'the toast' });
    assert.match(said, /^Auto-get is on for “Test Show”\. New episodes download as they air\./, 'before: "Following “Test Show”. …"');
    assert.equal(put.length, 1);
  } finally {
    await b.close();
  }
});

test('area 15: Settings says "Auto-get shows", in its words, from settings.js', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ME,
    '/api/follows': [{ title_id: SHOW.id, title: SHOW.title, poster: null, quality: '1080', max_bytes: null, backfill: false, followed_at: 1764720000, counts: {} }] } });
  try {
    await b.open('#/system');
    const card = await b.waitFor(() => {
      const row = document.querySelector('.follow-row');
      return row && { title: row.closest('.panel').querySelector('.panel-title').textContent.trim(), stop: row.querySelector('.icon-btn').getAttribute('aria-label'),
        grid: getComputedStyle(row).display };
    }, { what: 'the Auto-get card' });
    assert.deepEqual(card, { title: 'Auto-get shows', stop: 'Stop auto-get for Test Show', grid: 'grid' }, 'before: "Followed shows", "Unfollow Test Show"');
    await b.evaluate(() => {});
  } finally {
    await b.close();
  }
  const empty = await launch({ answers: { '/api/auth/session': ME } });
  try {
    await empty.open('#/system');
    await empty.waitFor(() => /None yet\. Choose Auto-get on a show\./.test(document.querySelector('.follow-list')?.textContent ?? ''),
      { what: 'before: "None yet. Choose Follow on a show."' });
  } finally {
    await empty.close();
  }
});

test('area 15: one synopsis at the body size, the header\'s sentence and the rest alike (desktop and phone)', { skip }, async () => {
  const long = `${'A sentence long enough to be the first one of a synopsis, '.repeat(3)}ending here. Then the rest of it, which the body shows.`;
  const film = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: long, poster: null, backdrop: null, genres: [], cast: [], directors: [], episodes: [] };
  for (const [viewport, mobile] of [[{ width: 1280, height: 800 }, false], [{ width: 390, height: 844 }, true]]) {
    const b = await launch({ viewport, mobile, answers: { [`/api/entertainment/title/movie/${film.id}`]: film, [`/api/entertainment/availability/movie/${film.id}`]: NOTHING } });
    try {
      await b.open(`#/title/movie/${film.id}`);
      const px = await b.waitFor(() => {
        const t = document.querySelector('#title-dialog[open] .title-tagline'), s = document.querySelector('#title-dialog[open] .synopsis');
        return t && s && { tagline: getComputedStyle(t).fontSize, synopsis: getComputedStyle(s).fontSize, body: getComputedStyle(document.body).fontSize };
      }, { what: 'the tagline and the synopsis' });
      assert.equal(px.synopsis, px.tagline, `${viewport.width}: before, 15/17 px on a desktop, 13/17 px on a phone (${JSON.stringify(px)})`);
      assert.ok(parseFloat(px.synopsis) <= parseFloat(px.body), JSON.stringify(px));
    } finally {
      await b.close();
    }
  }
});

test('area 15: Downloads names its groups by what is true ("4 paused" sat over "Active 4")', { skip }, async () => {
  const row = (n, extra) => ({ hash: String(n).repeat(40).slice(0, 40), name: `Film ${n}`, title: `Film ${n}`, size: 1e9, progress: 0.3, dlspeed: 0, upspeed: 0,
    state: 'pausedDL', paused: true, phase: 'paused', eta: 0, num_seeds: 0, num_leechs: 0, added_on: 1764720000, ...extra });
  const b = await launch({ answers: { '/api/torrents': { torrents: [row(1), row(2), row(3), row(4), row(5, { progress: 1, state: 'stalledUP', paused: false, phase: 'done' })],
    transfer: { dl_info_speed: 0, up_info_speed: 0 }, removed: [] } } });
  try {
    await b.open('#/downloads');
    const heads = await b.waitFor(() => {
      const h = [...document.querySelectorAll('.torrent-section h2')].map((x) => x.textContent.replace(/\s+/g, ' ').trim());
      return h.length === 2 && h;
    }, { what: 'the two groups' });
    assert.deepEqual(heads, ['Not finished 4', 'Finished 1'], 'before: "Active 4" under "4 paused"');
  } finally {
    await b.close();
  }
});

test('area 15 (#373 follow-up): a hero from the library says Resume for a title you are watching, Play otherwise', { skip }, async () => {
  const film = { id: 'tt0000077', kind: 'movie', title: 'Lib Film', year: '2020', description: 'A film.', poster: '/static/apple-touch-icon.png', backdrop: null, genres: [], runtime: '' };
  for (const [resume, word] of [[{ media_id: 9, position: 600 }, 'Resume'], [null, 'Play']]) {
    const b = await launch({ answers: { '/api/entertainment/recommendations': { hero: null, for_you: [], explore: [] },
      '/api/library': { items: [{ key: `movie:${film.id}`, kind: 'movie', name: film.title, title: film, files: [{ media: { id: 9 } }], resume }], total: 1, page: 1, page_size: 48 } } });
    try {
      await b.open('#/home');
      const said = await b.waitFor(() => document.querySelector('#home-hero .hero-actions .btn-primary')?.textContent.trim(), { what: 'the library hero' });
      assert.equal(said, word, resume ? 'before: "Play" while its tile said "Resume"' : 'guard: not watching, Play');
    } finally {
      await b.close();
    }
  }
});

// The desk's Play-press break (round 12's gate): a press begun on Play's waiting words ("Get & play", its <span>) and
// released after the library's answer made them "Play" was no click: the redraw replaced the span under the pointer.
test('the core path: a press held across Play\'s words changing (the library\'s answer) plays exactly once', { skip }, async () => {
  const film = { id: 'tt0000042', kind: 'movie', title: 'Sandbox Film', year: '2024', description: 'A test film.', poster: null, backdrop: null, genres: [], cast: [], directors: [], episodes: [], runtime: '112 min' };
  const media = { id: 42, title: 'Sandbox.Film.2024.1080p.mkv', rel_path: 'Films/Sandbox.Film.2024.1080p.mkv', kind: 'video', size: 2e9, browser_playable: true, mime: 'video/mp4' };
  let answer;
  const owned = new Promise((r) => { answer = r; });
  const b = await launch({ answers: { [`/api/entertainment/title/movie/${film.id}`]: film,
    [`/api/entertainment/availability/movie/${film.id}`]: () => owned } });
  try {
    await b.open(`#/title/movie/${film.id}`);
    const at = await b.waitFor(() => {
      const play = document.querySelector('#title-dialog[open] .hero-actions .btn-primary.is-pending');
      const word = play && [...play.querySelectorAll('span')].find((s) => s.textContent.trim());
      // After the sheet's opening (its finite animations; the waiting shimmer runs until the answer).
      if (!word || document.querySelector('#title-dialog').getAnimations({ subtree: true })
        .some((a) => a.playState === 'running' && a.effect.getComputedTiming().iterations !== Infinity)) return null;
      const r = word.getBoundingClientRect();
      window.playerOpens = 0;
      new MutationObserver(() => { if (document.querySelector('#player-dialog').open) window.playerOpens += 1; })
        .observe(document.querySelector('#player-dialog'), { attributes: true, attributeFilter: ['open'] });
      return { x: r.x + r.width / 2, y: r.y + r.height / 2, word: word.textContent.trim() };
    }, { what: 'Play waiting for the library, its words on screen' });
    assert.equal(at.word, 'Get & play', 'the press starts on the words the answer replaces (the review: else this tests nothing)');
    await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: at.x, y: at.y, button: 'left', clickCount: 1 });
    answer({ local: [{ media, season: null, episodes: [], position: 0, duration: 0, added_by: null }], downloads: [], downloads_error: null,
      network: null, indexing: false, checked_at: 0, version: 'v1' });
    await b.waitFor(() => !document.querySelector('#title-dialog .hero-actions .btn-primary').matches('.is-pending'), { what: 'the library\'s answer' });
    assert.notEqual(await b.evaluate(() => document.querySelector('#title-dialog .hero-actions .btn-primary').textContent.trim()), at.word === 'Play' ? '' : at.word,
      `the words changed under the held press (${at.word})`);
    await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: at.x, y: at.y, button: 'left', clickCount: 1 });
    await b.waitFor(() => window.playerOpens > 0, { what: 'the player (before: no click: the span pressed was replaced)' });
    await new Promise((r) => setTimeout(r, 1500)); // nothing presses it a second time meanwhile
    assert.equal(await b.evaluate(() => window.playerOpens), 1, 'exactly one press');
  } finally {
    await b.close();
  }
});

// ---------------------------------------------------------------- area 17: the picture picker

const openPicker = async () => {
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  document.querySelector('#account-menu').showPopover();
  document.querySelector('#menu-avatar').click();
  while (!document.querySelector('#avatar-pick').contains(document.activeElement)) await new Promise((r) => requestAnimationFrame(r));
};

test('area 17: icons at least 40 px on desktop and 44 px on phone; icon + color checked before first pick; a pick says "Picture saved"', { skip }, async () => {
  for (const [viewport, mobile, least, row] of [[{ width: 1280, height: 800 }, false, 40, 6], [{ width: 390, height: 844 }, true, 44, 6],
    [{ width: 375, height: 667 }, true, 44, 4]]) {
    let saved = null;
    const b = await launch({ viewport, mobile, answers: { '/api/auth/session': () => ({ ...ME, avatar: saved }),
      '/api/auth/avatar': (req) => { saved = req.body.avatar; return { ...ME, avatar: saved }; } } });
    try {
      await b.open('#/home');
      await b.waitFor(() => !!document.querySelector('#menu-avatar .av'), { what: 'the picture' });
      await b.evaluate(openPicker);
      const grid = await b.evaluate(() => {
        const faces = [...document.querySelectorAll('#avatar-pick .avatar-faces [role=radio]')], r = faces[0].getBoundingClientRect();
        const colors = [...document.querySelectorAll('#avatar-pick .avatar-colors [role=radio]')];
        const menu = document.querySelector('#account-menu').getBoundingClientRect();
        return {
          w: r.width, h: r.height,
          checkedFaces: faces.filter((f) => f.getAttribute('aria-checked') === 'true').length,
          checkedColors: colors.filter((c) => c.getAttribute('aria-checked') === 'true').length,
          inside: menu.right <= innerWidth && menu.left >= 0,
          right: Math.max(...[...faces, ...colors].map((f) => f.getBoundingClientRect().right)) <= menu.right,
        };
      });
      assert.ok(grid.w >= least && grid.h >= least, `${viewport.width}: ${grid.w}x${grid.h} (before: 25 px on a desktop, 38 px on a phone)`);
      assert.equal(grid.checkedFaces, 1, 'one icon checked before first pick');
      assert.equal(grid.checkedColors, 1, 'one color checked before first pick');
      assert.ok(grid.inside && grid.right, 'the menu and its picker stay on the screen');
      // The arrows go down one row (6 icons a row, 4 on a phone under 390 px wide).
      const at = await b.evaluate(() => [...document.querySelectorAll('#avatar-pick .avatar-faces button')].indexOf(document.activeElement));
      await b.key('ArrowDown');
      assert.equal(await b.evaluate(() => [...document.querySelectorAll('#avatar-pick .avatar-faces button')].indexOf(document.activeElement)), at + row);
      await b.evaluate(() => document.querySelector('#avatar-pick .avatar-faces [aria-label="Rocket"]').click());
      await b.waitFor(() => document.querySelector('#avatar-saved')?.textContent === 'Picture saved', { what: 'before: no word after a pick' });
      assert.equal(await b.evaluate(() => document.querySelector('#avatar-saved').getAttribute('role')), 'status');
      await b.evaluate(() => document.querySelector('#avatar-pick .avatar-colors [aria-label="Teal"]').click());
      await b.waitFor(() => document.querySelector('#menu-avatar .av')?.style.getPropertyValue('--hue') === '175', { what: 'color saved' });
      assert.equal(saved, '6:175');
    } finally {
      await b.close();
    }
  }
});

test('area 17: before a first pick, the checked icon and color match the picture shown', { skip }, async () => {
  const b = await launch({ answers: { '/api/auth/session': ME } });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('#menu-avatar .av'), { what: 'the picture' });
    await b.evaluate(openPicker);
    const got = await b.evaluate(() => {
      const av = document.querySelector('#menu-avatar .av');
      const onFaceBtn = document.querySelector('#avatar-pick .avatar-faces [aria-checked=true]');
      const onColorBtn = document.querySelector('#avatar-pick .avatar-colors [aria-checked=true]');
      return {
        face: av.querySelector('use').getAttribute('href'),
        hue: +av.style.getPropertyValue('--hue'),
        onFace: onFaceBtn.querySelector('use').getAttribute('href'),
        onHue: +onColorBtn.style.getPropertyValue('--hue'),
        focused: document.activeElement === onFaceBtn,
      };
    });
    const ring = (a, b) => Math.min(Math.abs(a - b), 360 - Math.abs(a - b));
    const nearest = Math.min(...[0, 28, 50, 130, 175, 215, 270, 320].map((x) => ring(x, got.hue)));
    assert.equal(got.onFace, got.face, 'the same face');
    assert.equal(ring(got.onHue, got.hue), nearest, JSON.stringify(got));
    assert.ok(got.focused, 'and the checked icon has the focus');
  } finally {
    await b.close();
  }
});

test('area 17: "Someone else…" is a plain "+", like no account\'s picture', { skip }, async () => {
  // Day 32: the tiles are the server's (the session answer's `accounts`), not a localStorage list.
  const b = await launch({ answers: { '/api/auth/session': { ...ME, accounts: [{ username: 'ana', avatar: null, asks: false }] } } });
  try {
    await b.open('#/home');
    const tiles = await b.waitFor(() => {
      const items = [...document.querySelectorAll('#menu-switch .menu-item')];
      return items.length === 2 && items.map((i) => ({ name: i.textContent.trim(), icon: i.querySelector('use')?.getAttribute('href'), add: !!i.querySelector('.av-add') }));
    }, { what: 'Who\'s watching?' });
    assert.deepEqual(tiles[1], { name: 'Someone else…', icon: '#i-plus', add: true }, 'before: the "?" picture, a face in the old default lime');
    assert.match(tiles[0].icon, /^#i-face[0-3]$/, 'guard: an account keeps its face');
  } finally {
    await b.close();
  }
});

// ---------------------------------------------------------------- area 18: TV width, nav state

test('area 18: at 1920 the hero\'s words start where the rows do, and its meta line is at least 18 px', { skip }, async () => {
  const hero = { id: 'tt1', kind: 'movie', title: 'Hero Film', year: '2020', description: 'A film.', poster: null, backdrop: null, rating: '7', runtime: '103 min', genres: ['Drama'] };
  const b = await launch({ viewport: { width: 1920, height: 1080 }, answers: { '/api/entertainment/recommendations': { hero, for_you: [hero], explore: [] } } });
  try {
    await b.open('#/home');
    const at = await b.waitFor(() => {
      const h1 = document.querySelector('#home-hero h1'), h2 = document.querySelector('#home-shelves h2');
      return h1 && h2 && { hero: h1.getBoundingClientRect().left, row: h2.getBoundingClientRect().left, meta: parseFloat(getComputedStyle(document.querySelector('#home-hero .meta-row')).fontSize) };
    }, { what: 'the hero and a row' });
    assert.ok(Math.abs(at.hero - at.row) <= 1, `before: the hero at 56, the rows at 168 (${JSON.stringify(at)})`);
    assert.ok(at.meta >= 18, `before: 13 px (${at.meta})`);
  } finally {
    await b.close();
  }
  // Guard: on a laptop both keep the page's gutter, as before.
  const laptop = await launch({ answers: { '/api/entertainment/recommendations': { hero, for_you: [hero], explore: [] } } });
  try {
    await laptop.open('#/home');
    const at = await laptop.waitFor(() => {
      const h1 = document.querySelector('#home-hero h1'), h2 = document.querySelector('#home-shelves h2');
      return h1 && h2 && [h1.getBoundingClientRect().left, h2.getBoundingClientRect().left];
    }, { what: 'the hero and a row' });
    assert.ok(Math.abs(at[0] - at[1]) <= 1, JSON.stringify(at));
  } finally {
    await laptop.close();
  }
});

test('area 18 (guard): one nav link is the current page on each of its routes; none on Search, and none underlined there', { skip }, async () => {
  const b = await launch({ answers: { '/api/entertainment/catalog': { items: [], has_more: false } } });
  try {
    await b.open('#/home');
    for (const [hash, want, title] of [['#/home', 'home', 'Home'], ['#/movies', 'movies', 'Movies'], ['#/series', 'series', 'TV Shows'],
      ['#/watchlist', 'watchlist', 'My List'], ['#/library', 'library', 'Library'], ['#/search?q=zz', '', 'Search']]) {
      await b.evaluate((x) => { location.hash = x; }, hash);
      await b.waitFor((t) => (t === 'Search' ? document.body.dataset.view === 'search' : document.title.startsWith(`${t} ·`)), { what: hash }, title);
      const got = await b.evaluate(() => [...document.querySelectorAll('.primary-nav [aria-current]')].map((a) => a.dataset.nav)
        .concat([...document.querySelectorAll('.primary-nav a')].filter((a) => getComputedStyle(a, '::after').content !== 'none').map((a) => `line:${a.dataset.nav}`)));
      assert.deepEqual(got, want ? [want, `line:${want}`] : [], hash);
    }
  } finally {
    await b.close();
  }
});
