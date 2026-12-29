'use strict';
// Run with node --test tests/d40_astra_browser.cjs. Chrome renders the complete app with fixture API answers.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { chrome, launch, text } = require('./sheet_browser.js');
const media = { id: 42, title: 'Sintel.2010.mp4', rel_path: 'Sintel.2010.mp4', kind: 'video', size: 2e8, mime: 'video/mp4', mtime: 1 };
const own = { kind: 'movie', name: 'Sintel', year: '2010', title: null, file_count: 1, files: [{ media }], summary: { ready: 1 } };
const title = { id: 'tt0000042', kind: 'movie', title: 'The Long Way Home', genres: ['Drama', 'Adventure'],
  description: 'A traveller returns home.', year: '2010', runtime: '93 min' };
const home = { hero: title, for_you: [title], explore: [] };
const show = { ...title, kind: 'series', episodes: [{ title: 'A new day', episode: 1, season: 1, overview: 'Dawn breaks.', released: '2010-01-01' }] };
const summary = { ready: 0, missing: 1, downloading: 0, upcoming: 0, unknown: 0, seasons: 1, complete: false };
const answers = {
  '/api/entertainment/recommendations': home,
  '/api/library': { items: [own], total: 1, page: 1, page_size: 24 },
  '/api/entertainment/catalog': { items: [{ ...title, title: 'Intel' }], corrected: 'Intel' },
  '/api/entertainment/title/series/tt0000042': show,
  '/api/entertainment/availability/series/tt0000042': { local: [], downloads: [], partial: false, summary,
    episodes: [{ ...show.episodes[0], status: 'missing', media_ids: [] }] },
  '/api/media/42': media, '/api/playback/42': { position: 0, duration: 0 },
  '/api/media/42/playback-info': { mode: 'direct', duration: 5844, video: { codec: 'h264' }, audio: [{ codec: 'aac', channels: 2 }] },
};
function screen(name, width, height, run, extra = {}) {
  test(name, { skip: !chrome() && 'Chrome required' }, async () => {
    const mobile = width < 900;
    const b = await launch({ viewport: { width, height }, mobile, answers: { ...answers, ...extra } });
    try {
      if (mobile) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
      await run(b);
    } finally {
      try { assert.deepEqual(await b.errors(), []); } finally { await b.close(); }
    }
  });
}

screen('Desktop feature keeps the title, facts, synopsis and action in one reading column', 1440, 900, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('.hero .hero-genres'));
  const r = await b.evaluate(() => {
    const box = s => document.querySelector('.hero ' + s).getBoundingClientRect();
    return [box('.hero-genres').top, box('.hero-title').top, box('.hero-desc').width, document.querySelector('.hero .btn-primary').innerText];
  });
  assert.ok(r[0] < r[1], 'genres introduce the title instead of separating it from the year');
  assert.ok(r[2] <= 500);
  assert.match(r[3], /Get & play/);
});

screen('Phone setup keeps both routes visible and the explanation intact', 375, 667, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('.hero.is-setup a'));
  const r = await b.evaluate(() => {
    const el = document.querySelector('.hero.is-setup'), p = el.querySelector('p');
    return [p.scrollHeight <= p.clientHeight, getComputedStyle(el).backgroundImage.includes('grain.png'),
      ...[...el.querySelectorAll('a')].map(a => a.offsetWidth >= 140 && a.getBoundingClientRect().bottom < innerHeight - 80)];
  });
  assert.deepEqual(r, [true, true, true, true]);
}, { '/api/entertainment/recommendations': { ...home, hero: null, setup: { title: 'Downloads need a VPN',
  text: 'Set up a connection to get more films. The films and shows you already have are ready to watch in your library.',
  actions: [{ label: 'Set up the VPN', href: '#/system' }, { label: 'Play your files', href: '#/library' }] } } });

screen('An exact local result survives a catalog correction and gets a named cover', 390, 844, async b => {
  await b.open('#/search?q=Sintel');
  await b.waitFor(() => document.querySelector('#search-results .poster-name'));
  const r = await b.evaluate(() => {
    const el = document.querySelector('#search-results .poster-name');
    return [el.textContent, document.querySelector('.search-respelled').hidden,
      getComputedStyle(el.parentElement).backgroundImage.includes('grain.png'),
      ...['global-q', 'library-q', 'search-page-q'].map(id => document.getElementById(id).getAttribute('autocorrect'))];
  });
  assert.deepEqual(r, ['Sintel', true, true, 'off', 'off', 'off']);
});

screen('Desktop episodes without stills keep the number and availability together', 1280, 800, async b => {
  await b.open('#/title/series/tt0000042');
  await b.waitFor(() => document.querySelector('.episode-placeholder')?.textContent === 'Get & play'); // #309: what its ▶ does
  const gap = await b.evaluate(() => {
    const box = s => document.querySelector('.episode ' + s).getBoundingClientRect();
    return box('.episode-text').left - box('.episode-index').right;
  });
  assert.ok(gap < 32, 'no empty thumbnail column between number and name: ' + gap);
});

// Same two-second fixture as d40_family_fixes. Hold the short-lived notice open for geometry checks.
const webm = require('fs').readFileSync(require('path').join(__dirname, 'd32_player_ui_browser.cjs'), 'utf8').match(/const WEBM = '([^']+)'/)[1];
// 30 seconds of blue video, 32x18 VP8 at 1 fps with a keyframe every two seconds.
// The short clip above cannot seek to the player's ten-second resume threshold.
const seekable = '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';
function playable(b, clip = webm) {
  return b.send('Page.addScriptToEvaluateOnNewDocument', { source: `{
      const d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
      Object.defineProperty(HTMLMediaElement.prototype, 'src', { ...d, set(v) {
        d.set.call(this, v.includes('/stream') ? 'data:video/webm;base64,${clip}' : v);
      } });
    }` });
}
for (const [w, h] of [[390, 844], [844, 390], [667, 375]]) {
  screen('Resume stays clear of the scrubber and transport at ' + w, w, h, async b => {
    await playable(b);
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
    const r = await b.evaluate(async () => {
      const notice = document.querySelector('.player-resumed');
      notice.firstChild.textContent = 'Resumed at 1:23:45';
      notice.hidden = false;
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const box = s => document.querySelector(s).getBoundingClientRect();
      const n = notice.getBoundingClientRect(), a = box('.player-resumed button');
      return { gap: box('.player-scrub').top - n.bottom, transport: n.top - box('.player-center').bottom,
        width: n.width, tap: document.elementFromPoint(a.x + a.width / 2, a.y + a.height / 2) === notice.lastChild };
    });
    assert.ok(r.tap && r.gap >= 8 && r.transport >= 4 && r.width <= 310, JSON.stringify(r));
  });
}

for (const enabled of [true, false]) {
  screen('Library names gaps once, downloads available ' + enabled, 390, 844, async b => {
    await b.open('#/library');
    await b.waitFor(() => document.querySelector('.collection-show .collection-counts'));
    const r = await b.evaluate(() => {
      const el = document.querySelector('.collection-show');
      return [el.innerText.match(/missing/gi)?.length, el.innerText.includes('Get 1 missing episode'),
        el.innerText.includes('1 missing'), el.innerText.includes('All aired')];
    });
    assert.deepEqual(r, [1, enabled, true, false]);
  }, { '/api/library': { items: [{ ...own, kind: 'series', name: show.title, title: show, metadata_available: true,
    summary: { ...summary, ready: 1 }, seasons: [{ ...summary, ready: 1, season: 1 }],
    files: [{ media, season: 1, episodes: [2] }] }], total: 1, page: 1, page_size: 24,
    errors: [], downloads_available: enabled, stats: { contributors: [], series: 1, movies: 0 } } });
}

screen('Phone without a backdrop gets a textured feature, never an empty black slot', 390, 844, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('#home-shelves .poster-fallback'));
  const r = await b.evaluate(() => ['.hero-scrim', '#home-shelves .poster-fallback'].map(selector => {
    const style = getComputedStyle(document.querySelector(selector)).backgroundImage;
    return style.includes('grain.png') && style.includes('radial-gradient');
  }));
  assert.deepEqual(r, [true, true]);
});

screen('Phone search offers immediate genre browsing before the first query', 390, 844, async b => {
  await b.open('#/search');
  const links = await b.evaluate(() => [...document.querySelectorAll('#search-results a')].map(a => ({
    route: a.hash, width: a.offsetWidth, height: a.offsetHeight })));
  assert.ok(links.length >= 6 && links.every(a => a.width >= 44 && a.height >= 44), JSON.stringify(links));
  assert.ok(!b.requests.some(r => r.path.includes('/catalog')), 'no catalog request to populate blank search');
  await b.click('#search-results a[href="#/movies?genre=Comedy"]');
  await b.waitFor(() => location.hash.includes('/movies?genre=Comedy'));
});

for (const single of [true, false]) {
  const group = { ...own, key: 'movie:42', file_count: single ? 1 : 2, size: 1e9,
    files: single ? own.files : [...own.files, { media: { ...media, id: 43 } }] };
  screen('Search suggestion for a local film ' + (single ? 'offers one-tap Play' : 'keeps the version chooser'), 390, 844, async b => {
    await playable(b, seekable);
    await b.open('#/search');
    await b.click('#search-page-q');
    for (const key of 'Sintel') await b.key(key);
    await b.waitFor(() => document.querySelector('#search-page-suggest .suggest-ready'));
    const badge = await b.evaluate(() => document.querySelector('#search-page-suggest .suggest-ready').dataset.badge);
    assert.equal(badge, single ? 'Play' : 'Ready');
    await b.click('#search-page-suggest .suggest-ready');
    if (single) {
      await b.waitFor(() => document.querySelector('.player-stage video')?.currentTime > .1);
      assert.equal(await b.evaluate(() => !!document.querySelector('.collection-files[open]')), false);
    } else {
      await b.waitFor(() => document.querySelectorAll('.collection-files[open] .local-match').length === 2);
      assert.equal(await b.evaluate(() => !!document.querySelector('.player-stage video')), false);
    }
  }, { '/api/entertainment/suggest': { movie: [], series: [], library: [] },
    '/api/library': { items: [group], total: 1, page: 1, page_size: 24 } });
}

screen('Landscape Home keeps Resume in reach alongside the featured film', 844, 390, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('.continuity-play') && document.querySelector('.hero .btn-primary'));
  const r = await b.evaluate(() => ['.hero .btn-primary', '.continuity-play'].map(s => {
    const { x, y, width, height, bottom } = document.querySelector(s).getBoundingClientRect();
    return [bottom, document.elementFromPoint(x + width / 2, y + height / 2)?.closest(s) != null];
  }));
  assert.ok(r.every(([bottom, hit]) => bottom <= 390 && hit), JSON.stringify(r));
}, { '/api/playback': [{ media_id: 42, media, position: 1300, duration: 5400, updated_at: 1796680000,
  display: { title: 'Sintel', subtitle: '2010', kind: 'movie' } }] });

screen('Portrait tools share one row and Options has the full touch width', 390, 844, async b => {
  await playable(b);
  await b.open('#/watch/42');
  await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
  const tools = await b.evaluate(() => [...document.querySelectorAll('.player-options button')]
    .filter(b => b.offsetWidth).map(b => [b.offsetTop, b.offsetWidth, b.offsetHeight]));
  assert.ok(tools.length >= 4 && tools.every(([top, w, h]) => top === tools[0][0] && w >= 44 && h >= 44), JSON.stringify(tools));
  await b.click('.player-controls .player-options > button:last-child');
  const rect = await b.evaluate(() => document.querySelector('.player-menu:not([hidden])').getBoundingClientRect().toJSON());
  assert.ok(rect.width >= 340 && rect.left >= 12 && rect.right <= 378, JSON.stringify(rect));
});

screen('A missing poster gets an illustrated skyline behind its media symbol', 390, 844, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('#home-shelves .poster-fallback'));
  const r = await b.evaluate(() => {
    const tile = document.querySelector('#home-shelves .poster-fallback');
    return [getComputedStyle(tile).backgroundImage.includes('linear-gradient'), tile.querySelector('.icon').getBoundingClientRect().top - tile.getBoundingClientRect().top, tile.offsetHeight];
  });
  assert.ok(r[0] && r[1] >= r[2] * .65, JSON.stringify(r));
});

screen('Phone Home shows the time left after the episode name', 390, 844, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('.continuity-sub'));
  const r = await b.evaluate(() => {
    const el = document.querySelector('.continuity-sub');
    return [el.innerText, el.scrollWidth <= el.clientWidth, el.scrollHeight <= el.clientHeight];
  });
  assert.match(r[0], /Second Thoughts.*56 sec left/);
  assert.ok(r[1] && r[2], JSON.stringify(r));
}, { '/api/playback': [{ media_id: 42, media, position: 124, duration: 180, updated_at: 1796680000,
  display: { title: 'Mr Halfway', subtitle: 'S2 E1 · Second Thoughts', kind: 'series' } }] });

const episodes = Array.from({ length: 10 }, (_, i) => ({ ...show.episodes[0], episode: i + 1 }));
const resumeSheet = position => ({
  '/api/playback/42': { position, duration: 30 },
  '/api/media/42/playback-info': { ...answers['/api/media/42/playback-info'], duration: 30 },
  '/api/entertainment/title/series/tt0000042': { ...show, episodes },
  '/api/entertainment/availability/series/tt0000042': { partial: false, downloads: [],
    local: [{ media, season: 1, episodes: [1], position, duration: 30, played_at: 1796680000 }],
    episodes: episodes.map(e => ({ ...e, status: e.episode === 1 ? 'ready' : 'missing', media_ids: e.episode === 1 ? [42] : [] })),
    summary: { ...summary, ready: 1, missing: 9, total: 10 } }
});

// Set CS_OLD_INDEX to exercise the actual previous release. CI simulates a cached shell
// by omitting the optional control from the local HTML. Both load the complete current JS.
const fs = require('node:fs');
const oldShell = process.env.CS_OLD_INDEX ? fs.readFileSync(process.env.CS_OLD_INDEX, 'utf8')
  : fs.readFileSync(require('node:path').join(__dirname, '../app/static/index.html'), 'utf8')
    .replace(/<button id="title-bar-resume"[^>]*>[\s\S]*?<\/button>/, '');
screen('An older HTML shell can start, sign in and scroll a new episode sheet', 390, 844, async b => {
  await b.open('#/title/series/tt0000042');
  await b.waitFor(() => document.querySelectorAll('.episode').length >= 4, { timeout: 4000 });
  assert.ok(b.requests.some(r => r.path === '/api/auth/session'));
  await b.evaluate(() => document.querySelectorAll('.episode')[3].scrollIntoView({ block: 'center' }));
  await b.waitFor(() => document.querySelector('#title-dialog.is-scrolled'));
  assert.equal(await b.evaluate(() => !!document.getElementById('title-bar-resume')), false);
}, { ...resumeSheet(10), '/': text(oldShell, 'text/html') });

screen('Five seconds into a short episode never offers a compact Resume', 390, 844, async b => {
  await b.open('#/title/series/tt0000042');
  await b.waitFor(() => document.querySelectorAll('.episode').length >= 4);
  await b.evaluate(() => document.querySelectorAll('.episode')[3].scrollIntoView({ block: 'center' }));
  await b.waitFor(() => document.querySelector('#title-dialog.is-scrolled'));
  assert.equal(await b.evaluate(() => document.getElementById('title-bar-resume').offsetWidth), 0);
}, resumeSheet(5));

screen('Scrolled phone episode header can resume the saved episode', 390, 844, async b => {
  await playable(b, seekable);
  await b.open('#/title/series/tt0000042');
  await b.waitFor(() => document.querySelector('.primary-slot button')?.textContent.includes('Resume'));
  const selector = '.sheet-bar button:not(.dialog-close)';
  assert.equal(await b.evaluate(s => document.querySelector(s)?.offsetHeight || 0, selector), 0);
  await b.evaluate(() => document.querySelectorAll('.episode')[3].scrollIntoView({ block: 'center' }));
  await b.waitFor(() => document.querySelector('#title-bar-resume')?.offsetWidth);
  const r = await b.evaluate(s => {
    const el = document.querySelector(s);
    return el && [el.textContent, el.offsetHeight, el.offsetWidth];
  }, selector);
  assert.ok(r && /Resume/.test(r[0]) && r[1] >= 44 && r[2] >= 44, JSON.stringify(r));
  // b.click scrolls the target into the center, which scrolls a pinned header back out of existence.
  const point = await b.evaluate(s => {
    const el = document.querySelector(s);
    const { x, y, width, height } = el.getBoundingClientRect();
    const tap = { x: x + width / 2, y: y + height / 2 };
    return el.contains(document.elementFromPoint(tap.x, tap.y)) && tap;
  }, selector);
  assert.ok(point);
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await b.waitFor(() => document.querySelector('.player-stage video')?.currentTime > 10.1);
  const t = await b.evaluate(() => document.querySelector('.player-stage video').currentTime);
  assert.ok(t < 13, 'resumed at ten seconds and advanced: ' + t);
  await b.click('#player-dialog .player-back');
  await b.waitFor(() => !document.querySelector('#player-dialog[open]'));
  await b.waitFor(() => document.querySelector('#title-bar-resume:focus'), { timeout: 2000 });
  assert.equal(await b.evaluate(() => {
    const el = document.activeElement, r = el.getBoundingClientRect();
    return el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
  }), true);
}, resumeSheet(10));

screen('Landscape captions have two clear lines between transport and timeline', 844, 390, async b => {
  await playable(b);
  await b.open('#/watch/42');
  await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
  await b.evaluate(() => {
    const btn = document.querySelector('.player-options button[aria-label^="Subtitles"]');
    btn.hidden = false;
    btn.classList.add('is-on');
    const subs = document.querySelector('.player-subs');
    subs.textContent = 'A whole line of dialogue\nand another underneath.';
  });
  // ResizeObserver sets the caption inset, then the bottom transition settles.
  const r = await b.waitFor(() => {
    const subs = document.querySelector('.player-subs');
    const height = document.querySelector('.player-controls').offsetHeight;
    if (!height || !subs.textContent.includes('another underneath.') || subs.getAnimations().length ||
        parseFloat(getComputedStyle(subs).bottom) !== height) return false;
    const box = s => document.querySelector(s).getBoundingClientRect();
    return [subs.getBoundingClientRect().top - box('.player-center').bottom,
      box('.player-scrub').top - subs.getBoundingClientRect().bottom];
  }, { timeout: 4000, what: 'two caption lines settled above the measured controls' });
  assert.ok(r[0] >= 10 && r[1] >= 8, JSON.stringify(r));
});

screen('Phone search is named Search in the accessibility tree and the lens focuses it', 390, 844, async b => {
  await b.open('#/home');
  const { nodes } = await b.send('Accessibility.getFullAXTree');
  assert.ok(nodes.some(n => n.role.value === 'combobox' && n.name?.value === 'Search'));
  await b.click('#global-q');
  assert.equal(await b.evaluate(() => document.activeElement.id), 'global-q');
});

screen('One season breakdown, even when another season is downloading', 390, 844, async b => {
  await b.open('#/title/series/tt0000042');
  await b.waitFor(() => document.querySelector('.season-completion')?.textContent.includes('downloading'));
  const r = await b.evaluate(() => {
    const text = document.getElementById('title-dialog').innerText;
    return [text.match(/\d+ downloading/g), document.querySelector('.season-completion').innerText];
  });
  assert.deepEqual(r, [['1 downloading'], '1 ready · 1 downloading · 8 not downloaded']);
}, { '/api/entertainment/title/series/tt0000042': { ...show, episodes: [...episodes, { ...episodes[0], season: 2 }] },
  '/api/entertainment/availability/series/tt0000042': { partial: false, downloads: [],
    local: [{ media, season: 1, episodes: [1], position: 124, duration: 180, played_at: 1796680000 }],
    episodes: [...episodes.map(e => ({ ...e, status: e.episode === 1 ? 'ready' : e.episode === 2 ? 'downloading' : 'missing',
      media_ids: e.episode === 1 ? [42] : [] })), { ...episodes[0], season: 2, status: 'downloading', media_ids: [] }],
    summary: { ...summary, ready: 1, missing: 8, downloading: 2, total: 11, seasons: 2 } } });

const shortFilm = { media_id: 42, media, position: 5, duration: 30, updated_at: 1796680000 };
screen('Home counts the last few seconds of a short film', 390, 844, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('.continuity-sub'));
  assert.equal(await b.evaluate(() => document.querySelector('.continuity-sub').innerText), '25 sec left');
}, { '/api/playback': [shortFilm] });

screen('Library gives a lone resume card a horizontal layout and an accurate time', 390, 844, async b => {
  await b.open('#/library');
  await b.waitFor(() => document.querySelector('.library-continue .card'));
  const r = await b.evaluate(() => {
    const el = document.querySelector('.library-continue .card');
    const text = el.querySelector('.card-body'), poster = el.querySelector('.poster');
    return [el.offsetWidth, text.getBoundingClientRect().left - poster.getBoundingClientRect().right,
      document.querySelector('.collection-section-head').getBoundingClientRect().top - el.getBoundingClientRect().bottom,
      el.querySelector('.card-meta').innerText];
  });
  assert.ok(r[0] >= 330 && r[1] >= 8 && r[2] < 50, JSON.stringify(r));
  assert.equal(r[3], '25 sec left');
  // #1125 (4b): Continue watching is drawn from Home's /api/playback (and next-up), not the library page's resume points.
}, { '/api/playback': [shortFilm], '/api/library': { items: [{ ...own, resume: shortFilm }], total: 1, page: 1, page_size: 24,
  errors: [], downloads_available: true, stats: { contributors: [], series: 0, movies: 1 } } });

screen('Portrait letterbox has a glow only with controls, touch reveals without pausing', 390, 844, async b => {
  await playable(b);
  await b.open('#/watch/42');
  await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
  await b.evaluate(async () => {
    const v = document.querySelector('.player-stage video');
    v.loop = true;
    v.muted = true;
    await v.play();
    document.querySelector('.player-stage').classList.remove('is-active');
  });
  const state = () => b.evaluate(() => {
    const v = document.querySelector('.player-stage video');
    const background = getComputedStyle(v).backgroundImage;
    return [v.paused, background.includes('radial-gradient'), background.includes('grain.png')];
  });
  assert.deepEqual(await state(), [false, false, false]);
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: 120, y: 205 }] });
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await b.waitFor(() => document.querySelector('.player-stage.is-active'));
  assert.deepEqual(await state(), [false, true, false]);
});

screen('A loading message never obscures an open player menu', 390, 844, async b => {
  await playable(b);
  await b.open('#/watch/42');
  await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
  const r = await b.evaluate(() => {
    const note = document.getElementById('player-note');
    note.textContent = 'Your library is busy with other films. Starting in a moment…';
    document.querySelector('.player-stage').classList.add('is-loading');
    const menu = document.querySelector('.player-menu');
    // Include the height of languages and subtitle timing controls.
    menu.style.height = "360px";
    menu.hidden = false;
    const n = note.getBoundingClientRect(), m = menu.getBoundingClientRect();
    const clear = n.bottom <= m.top || n.top >= m.bottom || getComputedStyle(note).visibility === 'hidden';
    menu.hidden = true;
    return [clear, note.offsetHeight > 0 && getComputedStyle(note).visibility === 'visible'];
  });
  assert.deepEqual(r, [true, true]);
});

screen('A long fallback title wraps beneath its poster', 390, 844, async b => {
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('#home-shelves .poster-fallback'));
  const r = await b.evaluate(() => {
    const el = document.querySelector('#home-shelves .card-title');
    return [el.innerText, el.scrollWidth <= el.clientWidth, el.scrollHeight <= el.clientHeight];
  });
  assert.ok(r[0].includes('Long Way') && r[1] && r[2], JSON.stringify(r));
});

// #309 (fewer words): the Auto-get explanation no longer stands under the buttons; its tap explains it.
screen('Phone show has no standing Auto-get line and keeps space for episode names', 390, 844, async b => {
  await b.open('#/title/series/tt0000042');
  await b.waitFor(() => document.querySelector('.episode-thumb'));
  const r = await b.evaluate(() => {
    const rect = s => document.querySelector(s).getBoundingClientRect();
    const lines = [...document.querySelectorAll('.title-headline .play-hint')].filter(n => !n.hidden && n.textContent.trim());
    return [lines.filter(n => /Auto-get|new episodes/i.test(n.textContent)).length,
      rect('.episode-text').width, rect('.episode-thumb').width];
  });
  assert.ok(r[0] === 0 && r[1] >= 184 && r[2] >= 80, JSON.stringify(r));
}, { '/api/entertainment/availability/series/tt0000042': { partial: false, downloads: [],
  local: [{ media, season: 1, episodes: [1], position: 124, duration: 180, played_at: 1796680000 }],
  episodes: [{ ...show.episodes[0], status: 'ready', media_ids: [42] }],
  summary: { ...summary, ready: 1, missing: 0, total: 1 } } });

screen('Short landscape has a dark backing behind transport and title', 844, 390, async b => {
  await playable(b);
  await b.open('#/watch/42');
  await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
  const r = await b.evaluate(() => {
    const style = s => getComputedStyle(document.querySelector(s));
    return [style('.player-center .player-big').backgroundColor, style('.player-head').backgroundImage];
  });
  assert.notEqual(r[0], 'rgba(0, 0, 0, 0)');
  assert.ok(r[1].includes('linear-gradient'));
});

screen('The Library continue card uses a known backdrop before a file frame', 390, 844, async b => {
  await b.open('#/library');
  await b.waitFor(() => document.querySelector('.library-continue .card'));
  // Image requests arrive asynchronously after the card is attached.
  await b.waitFor(() => [...document.querySelectorAll('.library-continue img')].some(i =>
    i.src.includes('/family-backdrop') && i.naturalWidth === 160));
  const images = b.requests.filter(r => r.path.includes('/media/42/thumbnail') || r.path.includes('/family-backdrop'));
  assert.ok(images.some(r => r.path.includes('/family-backdrop')), JSON.stringify(images.map(i => i.path)));
}, { '/family-backdrop': text('<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"/>', 'image/svg+xml'),
  // #1125 (4b): the row comes from /api/playback, whose points carry the catalog art in `display` (app/display.py describe).
  '/api/playback': [{ ...shortFilm, display: { title: title.title, subtitle: '2010', kind: 'movie', title_id: title.id,
    backdrop: '/family-backdrop', poster: null, season: null, episode: null } }],
  '/api/library': { items: [{ ...own, title: { ...title, backdrop: '/family-backdrop' }, resume: shortFilm }],
  total: 1, page: 1, page_size: 24, errors: [], downloads_available: true, stats: { contributors: [], series: 0, movies: 1 } } });

screen('A center touch on a hidden Pause target only wakes the player', 390, 844, async b => {
  await playable(b);
  await b.open('#/watch/42');
  await b.waitFor(() => document.querySelector('.player-stage video')?.readyState >= 1);
  const point = await b.evaluate(async () => {
    const v = document.querySelector('.player-stage video');
    v.loop = v.muted = true;
    await v.play();
    const stage = document.querySelector('.player-stage');
    stage.focus();
    stage.classList.remove('is-active');
    const rect = document.querySelector('.player-big').getBoundingClientRect();
    return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
  });
  await b.waitFor(() => getComputedStyle(document.querySelector('.player-center')).opacity === '0');
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await b.waitFor(() => document.querySelector('.player-stage.is-active'));
  assert.equal(await b.evaluate(() => document.querySelector('.player-stage video').paused), false);
});

const library = { items: [{ ...own, resume: shortFilm }], total: 1, page: 1, page_size: 24, errors: [],
  downloads_available: true, stats: { contributors: [], series: 0, movies: 1 } };
let releaseNext;
screen('Late next episode leaves the first Library card and More under the same finger', 390, 844, async b => {
  await b.open('#/library');
  await b.waitFor(() => document.querySelector('.library-continue .card-more'));
  const boxes = () => ['.library-continue .card', '.library-continue .card-more', '.collection-section-head'].map(s => {
    const { x, y, width, height } = document.querySelector(s).getBoundingClientRect();
    return [x, y, width, height];
  });
  const before = await b.evaluate(boxes);
  releaseNext([{ title: show, show: show.title, after_media_id: 58, season: 1, episode: 2, words: 'Next: S1 E2' }]);
  await b.waitFor(() => document.querySelectorAll('.library-continue .continue-wrap').length === 2);
  assert.deepEqual(await b.evaluate(boxes), before);
}, { '/api/playback': [shortFilm], '/api/library': library, '/api/playback/next-up': () => new Promise(resolve => { releaseNext = resolve; }) });

screen('Library Undo stays inside the horizontal resume card and restores it', 390, 844, async b => {
  await b.open('#/library');
  await b.waitFor(() => document.querySelector('.library-continue .card-more'));
  await b.click('.library-continue .card-more');
  await b.click('.card-menu:not([hidden]) button');
  await b.waitFor(() => document.querySelector('.continue-hidden button'));
  assert.ok(await b.evaluate(() => {
    const box = s => document.querySelector(s).getBoundingClientRect();
    const card = box('.library-continue .card'), undo = box('.continue-hidden'), button = box('.continue-hidden button');
    return undo.bottom <= card.bottom && button.top >= card.top && button.bottom <= card.bottom;
  }));
  await b.click('.continue-hidden button');
  await b.waitFor(() => !document.querySelector('.continue-hidden') && document.querySelector('.library-continue .card-more')?.offsetWidth);
}, { '/api/playback': [shortFilm], '/api/library': library, '/api/playback/42/restore': {} });

screen('Desktop browse keeps its genre selection and sorted card caption in sync', 1440, 900, async b => {
  await b.open('#/movies');
  await b.waitFor(() => document.querySelector('#browse-grid .card-title'));
  await b.evaluate(() => [...document.querySelectorAll('#genre-chips button')].find(el => el.textContent === 'Comedy').click());
  await b.waitFor(() => document.querySelector('#browse-status').textContent === 'Popular movies in Comedy');
  await b.evaluate(() => {
    const sort = document.querySelector('#browse-sort');
    sort.value = 'year';
    sort.dispatchEvent(new Event('change'));
  });
  await b.waitFor(() => document.querySelector('#browse-status').textContent === 'Newest movies in Comedy');
  assert.deepEqual(await b.evaluate(() => [...document.querySelectorAll('#genre-chips [aria-pressed=true]')].map(el => el.textContent)), ['Comedy']);
  assert.equal(await b.evaluate(() => document.querySelector('#browse-grid .card-title').textContent), title.title);
  assert.ok(b.requests.some(r => r.path.endsWith('/catalog') && new URLSearchParams(r.query).get('sort') === 'year'));
}, { '/api/entertainment/catalog': { items: [title], total_exact: false, has_more: false } });
