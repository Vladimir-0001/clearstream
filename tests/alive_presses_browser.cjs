'use strict';
// #335 part 2 PR B (docs/UI.md "#335 part 2"): a button that waits on the server shows it is alive, in its own place and
// size, and stops once the answer lands. Before, these only greyed out (0.45 opacity) and sat still for seconds.
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here; the answers that matter are
// held, so the wait is as long as the test wants. Normal and reduced motion.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/alive_presses_browser.cjs. Skipped without Chrome or Chromium.
// B1  Continue watching: Hide (from the card's ⋯, the touch layout headless Chrome gets) held by the server pulses the ⋯; its Undo, held, has a line moving along its foot
//     (a pulse under reduced motion); neither moves nor changes size
// B2  Sign out held in the line: the menu item has the moving line until it lands
// B3  "More versions" in the chooser, held: the button has the moving line until the list updates
// B4  Not interested on Home's hero lands but Home's redraw fails (503): the button stops waiting (#1245 r1: it stayed
//     disabled and moving for good); a held press is aria-busy and the re-enable clears it
// Every held answer is waited for by its request (not a fixed time), so a slow machine can't read the look too early.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
// A press's look, as drawn: its box, its own animation and background (the line) and its icon's animation.
const look = (sel) => {
  const el = document.querySelector(sel);
  if (!el) return null;
  const r = el.getBoundingClientRect(), s = getComputedStyle(el), icon = el.querySelector('.icon');
  return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), disabled: el.disabled,
    animation: s.animationName, line: /gradient/.test(s.backgroundImage), icon: icon ? getComputedStyle(icon).animationName : null,
    busy: el.getAttribute('aria-busy') };
};
const box = (l) => ({ x: l.x, y: l.y, w: l.w, h: l.h });
// The page's request for `path` (and `method`) has reached the test's answers.
const asked = async (b, path, method = null, limit = 15000) => {
  const end = Date.now() + limit;
  while (!b.requests.some((r) => r.path === path && (!method || r.method === method))) {
    if (Date.now() > end) throw new Error(`no ${method ?? ''} ${path} request within ${limit} ms`);
    await wait(50);
  }
};
// `sel`'s box is the same on two looks and nothing holding it is still animating in (a menu's opening lift, a shelf
// drawing): the moment a person would press it. Before (#1245 r2) a fixed wait, which a loaded machine outran.
const steady = async (b, sel, limit = 15000) => {
  const end = Date.now() + limit;
  let last = null;
  for (;;) {
    const now = await b.evaluate((s) => {
      const el = document.querySelector(s);
      if (!el) return null;
      const moving = document.getAnimations().some((a) => a.playState === 'running'
        && a.effect?.getComputedTiming?.().iterations !== Infinity && a.effect?.target?.contains?.(el));
      const r = el.getBoundingClientRect();
      return moving ? 'moving' : [r.x, r.y, r.width, r.height].map(Math.round).join(',');
    }, sel);
    if (now && now !== 'moving' && now === last) return;
    if (Date.now() > end) throw new Error(`${sel} never held still (${now})`);
    last = now;
    await wait(150);
  }
};
// A press within CARD_TAP_QUIET (350 ms) of any scroll opens the card, not its ⋯ (app.js cardMenu): a person's press
// comes once the page is still, so the test's does too.
const quiet = (b) => b.waitFor(() => {
  if (!window.__still) { window.__still = { at: performance.now() }; addEventListener('scroll', () => { window.__still.at = performance.now(); }, { capture: true, passive: true }); }
  return performance.now() - window.__still.at > 400;
}, { what: 'the page still for 400 ms' });
const motion = (b, reduced) => reduced && b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });

const media = (id, title) => ({ id, title, kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1796680000, rel_path: `Synthetic/${title}`,
  has_poster: false, browser_playable: true });
const entry = (id, name, kind, at) => ({ media_id: id, position: 900, duration: 3000, played_at: at, updated_at: at, media: media(id, `${name}.mp4`),
  display: { title: name, subtitle: kind === 'movie' ? '2023' : 'S1 E1 · Pilot', kind, title_id: `tt90${id}`, season: kind === 'movie' ? undefined : 1,
    episode: kind === 'movie' ? undefined : 1, backdrop: null, poster: null } });

for (const reduced of [false, true]) {
  test(`B1${reduced ? ' (reduced motion)' : ''}: a held Continue Hide pulses the ⋯; a held Undo shows a ${reduced ? 'pulsing' : 'moving'} line; neither moves`, { skip, timeout: 60000 }, async () => {
    let hold = null;
    const held = () => new Promise((resolve) => { hold = () => resolve({}); });
    const b = await launch({ viewport: { width: 1440, height: 900 }, answers: {
      '/api/playback': [entry(901, 'Show A', 'series', 1796680000), entry(902, 'Film Beta', 'movie', 1796675000)],
      '/api/playback/next-up': [],
      '/api/playback/902': held,
      '/api/playback/902/restore': held,
    } });
    try {
      await motion(b, reduced);
      await b.open('#/home');
      const x = 'section.shelf[aria-label="Continue watching"] .continue-wrap:has([aria-label="More for Film Beta"]) .card-more';
      await b.waitFor((sel) => !!document.querySelector(sel), { what: 'the card ⋯' }, x);
      await steady(b, x);
      await quiet(b);
      const before = await b.evaluate(look, x);
      assert.ok(before.w > 0 && before.h > 0, 'the ⋯ is on screen: ' + JSON.stringify(before));
      await b.click(x);
      await b.waitFor(() => !!document.querySelector('.card-menu:not([hidden]) button'), { what: 'the card menu' });
      // Pressed in place: the harness's click centres its target first, and that scroll would move the ⋯ too.
      await b.evaluate(() => document.querySelector('.card-menu:not([hidden]) button').click());
      await asked(b, '/api/playback/902', 'DELETE');
      const hiding = await b.evaluate(look, x);
      assert.equal(hiding.disabled, true);
      assert.deepEqual(box(hiding), box(before), 'the ⋯ stays in place');
      assert.equal(hiding.icon, 'wait-pulse', 'its icon pulses: ' + JSON.stringify(hiding));
      hold();
      const u = 'section.shelf[aria-label="Continue watching"] .continue-hidden button';
      await b.waitFor((sel) => !!document.querySelector(sel), { what: 'Undo' }, u);
      await steady(b, u);
      const undo = await b.evaluate(look, u);
      await b.evaluate((sel) => document.querySelector(sel).click(), u);
      await asked(b, '/api/playback/902/restore');
      const undoing = await b.evaluate(look, u);
      assert.equal(undoing.disabled, true);
      assert.deepEqual(box(undoing), box(undo), 'Undo stays in place and size');
      assert.equal(undoing.animation, reduced ? 'wait-pulse' : 'wait-line', JSON.stringify(undoing));
      assert.equal(undoing.line, true, 'a line along its foot');
      hold();
      await b.waitFor((sel) => !document.querySelector(sel), { what: 'Undo landed' }, u);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

test('B2: a held Sign out shows a moving line on its menu item until it lands', { skip, timeout: 60000 }, async () => {
  let hold = null;
  const b = await launch({ answers: { '/api/auth/logout': () => new Promise((resolve) => { hold = () => resolve({}); }) } });
  try {
    await b.open('#/home');
    await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
    await b.evaluate(() => document.querySelector('#account-menu').showPopover());
    await steady(b, '#logout-btn'); // the menu's opening lift done
    const before = await b.evaluate(look, '#logout-btn');
    assert.equal(before.animation, 'none');
    await b.evaluate(() => document.querySelector('#logout-btn').click());
    await asked(b, '/api/auth/logout');
    const out = await b.evaluate(look, '#logout-btn');
    assert.equal(out.animation, 'wait-line', JSON.stringify(out));
    assert.equal(out.line, true);
    assert.equal(out.busy, 'true', 'a screen reader hears it is busy');
    assert.deepEqual(box(out), box(before), 'the item stays in place and size');
    hold();
    await b.waitFor(() => !document.querySelector('#logout-btn')?.disabled, { what: 'the sign-out landed' });
    await b.waitFor(() => !document.querySelector('#logout-btn')?.hasAttribute('aria-busy'), { what: 'aria-busy cleared' });
    assert.equal((await b.evaluate(look, '#logout-btn')).animation, 'none', 'no line once it lands');
  } finally {
    await b.close();
  }
});

test('B3: a held "More versions" shows a moving line on its button until the list updates', { skip, timeout: 60000 }, async () => {
  const film = { id: 'tt0000335', kind: 'movie', title: 'Sandbox Film', year: '2024', description: 'A test film.', poster: null,
    backdrop: null, genres: [], cast: [], directors: [], episodes: [] };
  const item = { id: 62, title: 'Sandbox.Film.2024.1080p.mkv', rel_path: 'films/sandbox.mkv', kind: 'video', size: 2e9, browser_playable: true, mime: 'video/mp4' };
  const release = { title: 'Sandbox.Film.2024.1080p.WEB', provider: 'catalog_index', torrent_url: 'tok-1', availability: { level: 'good', label: '14 sharing' },
    confidence: {}, size_bytes: 1e9, quality: { resolution: 1080 }, tier_label: 'Full HD', member_label: 'Full HD', compat: { level: 'browser' } };
  const lookup = { title: film, target: {}, choices: [{ label: 'Full HD', tier: '1080', release, alternates: [] }], packs: [], errors: [], excluded: {},
    queries: [], seen: 1, complete: true, settled: true, sources: 1, confident: false, local: null, more: 'available' };
  let hold = null;
  const b = await launch({ mobile: true, viewport: { width: 390, height: 844 }, answers: {
    [`/api/entertainment/title/movie/${film.id}`]: film,
    [`/api/entertainment/availability/movie/${film.id}`]: { local: [{ media: item, season: null, episodes: [], position: 245, duration: 6000, added_by: null }],
      downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 1795296488, version: 'v1', episodes: [] },
    [`/api/entertainment/releases/movie/${film.id}`]: (req) => /more=true/.test(req.query)
      ? new Promise((resolve) => { hold = () => resolve({ ...lookup, more: 'done' }); }) : lookup,
    '/api/media/62/playback-info': { direct: true, audio: [] },
    '/api/media/62/subtitles': [],
  } });
  try {
    await b.open(`#/title/movie/${film.id}`);
    await b.waitFor(() => !!document.querySelector('#title-dialog[open] [data-row=replace]'), { what: 'Find another copy' });
    await b.click('#title-dialog[open] [data-row=replace]');
    const more = '.chooser .diag-actions .btn-secondary';
    await b.waitFor((sel) => /More versions/.test(document.querySelector(sel)?.textContent ?? ''), { what: 'More versions' }, more);
    await steady(b, more);
    const before = await b.evaluate(look, more);
    await b.evaluate((sel) => document.querySelector(sel).click(), more);
    const end = Date.now() + 15000;
    while (!b.requests.some((r) => r.path === `/api/entertainment/releases/movie/${film.id}` && /more=true/.test(r.query))) {
      assert.ok(Date.now() < end, 'the More versions request came');
      await wait(50);
    }
    const asking = await b.evaluate(look, more);
    assert.equal(asking.animation, 'wait-line', JSON.stringify(asking));
    assert.deepEqual(box(asking), box(before), 'the button stays in place and size');
    hold();
    await b.waitFor((sel) => !/More versions/.test(document.querySelector(sel)?.textContent ?? ''), { what: 'the list updated' }, more);
  } finally {
    await b.close();
  }
});

test('B4: Not interested on the hero lands but Home\'s redraw fails: the button stops waiting', { skip, timeout: 60000 }, async () => {
  const film = { id: 'tt0001245', kind: 'movie', title: 'Sandbox Pick', year: '2001', rating: '7.0', runtime: '100 min',
    description: 'A quiet film.', backdrop: null, poster: null, genres: ['Drama'] };
  let homeAsks = 0;
  const b = await launch({ viewport: { width: 1280, height: 900 }, answers: {
    '/api/entertainment/watchlist': [],
    // The first Home answer draws the hero; every later one fails, as a busy server's would.
    '/api/entertainment/recommendations': () => (++homeAsks === 1
      ? { hero: film, for_you: [], explore: [], personalized: true, stale: false } : reply(503, { detail: 'busy' })),
    '/api/entertainment/recommendations/refresh': reply(503, { detail: 'busy' }),
    [`/api/entertainment/recommendations/dismiss/movie/${film.id}`]: reply(204),
  } });
  try {
    await b.open('#/home');
    const x = '#home-hero .hero-dismiss';
    await b.waitFor((sel) => !!document.querySelector(sel), { what: 'Not interested on the hero' }, x);
    await b.click(x);
    await asked(b, `/api/entertainment/recommendations/dismiss/movie/${film.id}`, 'PUT');
    await b.waitFor((sel) => { const el = document.querySelector(sel); return !!el && !el.disabled && !el.hasAttribute('aria-busy'); },
      { what: 'the hero\'s button no longer waiting' }, x);
    assert.ok(homeAsks >= 2, `Home asked again and failed (${homeAsks} asks)`);
    assert.equal((await b.evaluate(look, x)).animation, 'none', 'no line once it settled');
  } finally {
    await b.close();
  }
});
