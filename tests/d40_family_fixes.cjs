'use strict';
// Day 40 family fixes (docs/STREAMING.md "Day 40: family fixes"): the beta user team's findings on the web player,
// replayed on the real openPlayer in the shared harness on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d40_family_fixes.cjs
// F1  a title still downloading, the device offline for a while, then back: the calm "Lost the connection" words the
//     whole time (never "Stuck: this device can't load the stream…"), and the film asked for again within seconds of
//     the link coming back (before: the harsh words stayed 20 s after the reconnect, the backoff ran on to 15 s).
// H1-H3 (real Chrome, tests/sheet_browser.js): Home's hero never changes title under the viewer.
// H1  My List on the hero, to My List and back Home: the same hero (a saved title is never the next slate's hero, so
//     before a second press to undo hit another title at the same spot), and that second press removes it.
// H2  a new Home answer while the pointer rests on the hero: the shown title stays until the pointer leaves it.
// H3  Not interested on the hero, the pointer on it: the next title comes at once (the viewer asked for it).
//     H1 also covers a route race: My List's answer landing after the URL moved to Home wrote "#/watchlist" back.
// P1-P2 (real Chrome, desktop 1440x900, a 2 s WebM as the film): the player's overlays never cover each other.
// P1  "Still downloading · you can watch up to 6:24" with "Resumed at 2:50 · Start over" up: the pill sits above that row
//     (at a fixed 118 px it covered it).
// P2  the seek preview at the scrubber's right end with Up next up: the card steps aside while the preview shows ("21:48"
//     sat under the card) and comes back when the pointer leaves the scrubber.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');
const { launch, chrome, reply } = require('./sheet_browser.js');

const LEVEL = 'hlsLevelLoaded';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const IGNORE = ['audioCheck', 'slowStart', 'hideResumed', 'deferredFallback', 'hideChrome'];
const down = () => Promise.reject(Object.assign(new TypeError('Failed to fetch'), { status: 0 }));

// A film at 1:40, 20 s buffered, still downloading. `w.off`: nothing answers (the device's own link is down).
async function world({ ahead = 20 } = {}) {
  const info = { mode: 'remux', duration: 3000, audio: [{ codec: 'aac', channels: 2, language: 'eng' }],
    downloading: { fraction: 0.5, playable_seconds: 1500, speed: 900000, arriving: true } };
  const nav = { vendor: 'Google Inc.', userAgent: 'Chrome test', onLine: true };
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 100, limit: 7200, ignore: IGNORE,
    intervals: (fn) => !/audioWatch/.test(fn.toString()), info, context: { navigator: nav } });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  const w = { t, nav, off: false, notes: [] };
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => (opened && w.off && !/^\/api\/playback\//.test(url) ? down() : api(url, opts));
  await t.open(); await t.answer();
  opened = true;
  const fetch = t.ctx.fetch;
  t.ctx.fetch = (url, opts) => (w.off ? down() : fetch(url, opts));
  const v = w.v = t.video();
  v.readyState = 4;
  v.seekable = v.buffered = range(0, ahead);
  t.client()?.fire(LEVEL, { details: { live: true, edge: ahead } });
  await t.plays(0);
  w.second = async () => {
    for (let k = 0; k < 4; k++) {
      if (!v.paused && v.currentTime + 0.25 <= v.buffered.end(0)) { v.currentTime += 0.25; v.emit('timeupdate'); }
      await t.advance(250, { answer: !w.off });
      if (t.note()) w.notes.push([t.noteParts().sentence, t.note()].filter(Boolean).join(' / '));
    }
  };
  w.seconds = async (n) => { for (let i = 0; i < n; i++) await w.second(); };
  // hls.js's fatal network error, as Chrome offline gives it (no response code).
  w.fatal = () => t.client()?.raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError', fatal: true, response: { code: 0 } });
  return w;
}

test('F1. a downloading title offline for 45 s: calm "Lost the connection" words, never "Stuck", and asked for again within seconds of the link coming back', async () => {
  const w = await world();
  const { t } = w;
  await w.seconds(3);
  w.off = true; w.nav.onLine = false;
  for (let i = 0; i < 45; i++) { if (i % 3 === 0) w.fatal(); await w.second(); }
  const during = w.notes.splice(0);
  assert.ok(!during.some((n) => /Stuck|can’t load/.test(n)), `offline said: ${[...new Set(during)].join(' | ')}`);
  assert.ok(during.some((n) => /^Lost the connection — it’ll pick up where you were\./.test(n)), `offline said: ${[...new Set(during)].join(' | ')}`);
  const before = t.requests.length;
  w.off = false; w.nav.onLine = true;
  await w.seconds(5);
  assert.ok(t.requests.length > before, `a new session within 5 s of the link coming back (${t.requests.length} vs ${before}); said ${[...new Set(w.notes)].join(' | ')}`);
  assert.ok(!w.notes.some((n) => /Stuck/.test(n)), `after the reconnect it said: ${[...new Set(w.notes)].join(' | ')}`);
});

// ---------- H: Home's hero (real Chrome)
const noChrome = !chrome() && 'no Chrome or Chromium';
// D40_SHOTS=DIR saves each case's screen (before its check) as DIR/NAME.png: the PR's real-Chrome pictures.
const shot = async (b, name) => {
  if (!process.env.D40_SHOTS) return;
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  require('fs').writeFileSync(require('path').join(process.env.D40_SHOTS, `${name}.png`), Buffer.from(data, 'base64'));
};
const ART = `data:image/svg+xml,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="#334455"/></svg>')}`;
const film = (n) => ({ id: `tt04000${n}`, kind: 'movie', title: `Hero ${n}`, year: '2001', rating: '7.0', runtime: '100 min',
  description: 'A quiet film.', backdrop: ART, poster: ART, genres: ['Drama'] });
// Home with `hero.now` as the server's hero; every write a test makes is in `writes` ("PUT movie/tt040001").
async function home() {
  // Each Home answer names its own second pick ("Pick #N" for the Nth ask), so a test sees that answer drawn.
  const hero = { now: film(1) }, writes = [], saved = [];
  let homeAsks = 0;
  const write = (req) => {
    writes.push(`${req.method} ${req.path.split('/').slice(-2).join('/')}`);
    if (req.path.includes('/watchlist/')) req.method === 'PUT' ? saved.push({ ...film(1), added_at: 1 }) : saved.splice(0);
    return reply(204);
  };
  const b = await launch({ viewport: { width: 1280, height: 900 }, mobile: false, answers: {
    '/api/entertainment/watchlist': () => saved,
    '/api/entertainment/recommendations': () => ({ hero: hero.now, for_you: [film(7), { ...film(8), title: `Pick #${++homeAsks}` }], explore: [], personalized: true, stale: false }),
    '/api/entertainment/recommendations/refresh': () => ({ hero: hero.now, for_you: [film(7), film(8)], explore: [], personalized: true, stale: false }),
    [`/api/entertainment/watchlist/movie/${film(1).id}`]: write,
    [`/api/entertainment/recommendations/dismiss/movie/${film(1).id}`]: write,
    [`/api/entertainment/recommendations/dismiss/movie/${film(7).id}`]: write,
  } });
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('#home-hero .hero-title')?.textContent === 'Hero 1', { what: 'Hero 1' });
  const asks = () => b.requests.filter((r) => r.path === '/api/entertainment/recommendations').length;
  const title = () => b.evaluate(() => document.querySelector('#home-hero .hero-title')?.textContent);
  // The Nth Home answer has come and been drawn: its own "Pick #N" is on the shelves (the hero's draw, or its wait
  // for the pointer to leave, happens in the same step as the shelves').
  const answered = async (n) => {
    await b.waitFor((k) => document.querySelector('#home-shelves')?.textContent.includes(`Pick #${k}`), { what: `Home answer ${n} drawn` }, n);
    assert.ok(asks() >= n, `Home asked again (${asks()} asks)`); };
  const point = async (selector) => {
    const box = await b.evaluate((sel) => { const r = document.querySelector(sel).getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 3 }; }, selector);
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...box });
  };
  return { b, hero, writes, asks, title, answered, point };
}

test('H1. My List on the hero, to My List and back: the same hero, and a second press removes that title', { skip: noChrome, timeout: 60000 }, async () => {
  const { b, hero, writes, title, answered, asks } = await home();
  try {
    await b.click('#home-hero [data-watch]');
    await b.waitFor(() => document.querySelector('#home-hero [data-watch]')?.getAttribute('aria-pressed') === 'true', { what: 'saved' });
    hero.now = film(2); // the server: a saved title is a seed, never the regenerated slate's hero
    const before = asks();
    await b.evaluate(() => { location.hash = '#/watchlist'; });
    await b.waitFor(() => !document.querySelector('#view-watchlist')?.hidden, { what: 'My List' });
    await b.evaluate(() => { location.hash = '#/home'; });
    await b.waitFor(() => !document.querySelector('#view-home')?.hidden, { what: 'Home' });
    await answered(before + 1);
    await shot(b, 'h1-home-after-my-list');
    assert.equal(await title(), 'Hero 1', 'the hero the viewer pressed My List on is still there');
    await b.click('#home-hero [data-watch]');
    await b.waitFor(() => document.querySelector('#home-hero [data-watch]')?.getAttribute('aria-pressed') === 'false', { what: 'removed' });
    assert.deepEqual(writes, [`PUT movie/${film(1).id}`, `DELETE movie/${film(1).id}`]);
    // Refresh picks is an ask for new ones: the next title comes.
    await b.click('.picks-refresh');
    await b.waitFor(() => document.querySelector('#home-hero .hero-title')?.textContent === 'Hero 2', { what: 'Hero 2 after Refresh' });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('H2. a new Home answer while the pointer rests on the hero: the title stays until the pointer leaves', { skip: noChrome, timeout: 60000 }, async () => {
  const { b, hero, writes, title, answered, asks, point } = await home();
  try {
    await point('#home-hero');
    assert.ok(await b.evaluate(() => document.querySelector('#home-hero').matches(':hover')), 'the pointer is on the hero');
    hero.now = film(2);
    const before = asks();
    await b.evaluate((id) => document.querySelector(`.card-remove[aria-label="Not interested in Hero 7"]`).click(), film(7).id);
    await answered(before + 1);
    assert.deepEqual(writes, [`PUT movie/${film(7).id}`]);
    await shot(b, 'h2-pointer-on-hero');
    assert.equal(await title(), 'Hero 1', 'no new title under the pointer');
    await point('#home-shelves');
    await b.waitFor(() => document.querySelector('#home-hero .hero-title')?.textContent === 'Hero 2', { what: 'Hero 2 once the pointer left' });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('H3. Not interested on the hero, the pointer on it: the next title comes at once', { skip: noChrome, timeout: 60000 }, async () => {
  const { b, hero, writes } = await home();
  try {
    hero.now = film(2);
    await b.click('#home-hero .hero-dismiss');
    await b.waitFor(() => document.querySelector('#home-hero .hero-title')?.textContent === 'Hero 2', { what: 'Hero 2 under the pointer' });
    assert.ok(await b.evaluate(() => document.querySelector('#home-hero').matches(':hover')), 'the pointer stayed on the hero');
    assert.deepEqual(writes, [`PUT movie/${film(1).id}`]);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// ---------- P: the player's overlays (real Chrome)
const WEBM = require('fs').readFileSync(require('path').join(__dirname, 'd32_player_ui_browser.cjs'), 'utf8').match(/const WEBM = '([^']+)'/)[1];
const FILM = `(() => { const url = 'data:video/webm;base64,${WEBM}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } }); })();`;
async function player() {
  const b = await launch({ viewport: { width: 1440, height: 900 }, mobile: false, answers: {
    '/api/media/42': { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 },
    '/api/media/42/playback-info': { mode: 'direct', reason: 'Plays as it is', duration: 5844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] },
    '/api/playback/42': { position: 0, duration: 0 } } });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: FILM });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'the film' });
    return b;
  } catch (e) { await b.close(); throw e; }
}
const frames = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));

test('P1. "Still downloading" with "Resumed at · Start over" up: the pill sits above that row, not on it', { skip: noChrome, timeout: 60000 }, async () => {
  const b = await player();
  try {
    await b.evaluate(() => {
      document.querySelector('.player-resumed').hidden = false; // its 8 s after a resumed start
      document.querySelector('#player-note').textContent = 'Still downloading · you can watch up to 6:24';
    });
    await frames(b);
    const r = await b.evaluate(() => {
      const box = (s) => document.querySelector(s).getBoundingClientRect().toJSON(), over = document.querySelector('.player-resumed .btn');
      const o = over.getBoundingClientRect();
      return { note: box('#player-note'), row: box('.player-resumed'), scrub: box('.player-scrub'), start: document.elementFromPoint(o.x + o.width / 2, o.y + o.height / 2) === over };
    });
    await shot(b, 'p1-pill-and-resumed-row');
    assert.ok(r.note.height > 0, 'the pill shows');
    assert.ok(r.note.bottom <= r.row.top, `the pill (bottom ${r.note.bottom}) is above "Resumed at" (top ${r.row.top})`);
    assert.ok(r.note.bottom <= r.scrub.top, 'and above the scrubber');
    assert.ok(r.start, '"Start over" is the thing under its own centre');
    // Without the row the pill comes back down to its place over the scrubber.
    await b.evaluate(() => { document.querySelector('.player-resumed').hidden = true; });
    await frames(b);
    const low = await b.evaluate(() => [document.querySelector('#player-note').getBoundingClientRect().bottom, document.querySelector('.player-scrub').getBoundingClientRect().top]);
    assert.ok(low[0] <= low[1] && low[0] > r.note.bottom, `the pill follows the controls down (${low[0]} vs ${r.note.bottom}, scrubber at ${low[1]})`);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('P2. the seek preview at the end of the scrubber with Up next up: the card steps aside, and comes back after', { skip: noChrome, timeout: 60000 }, async () => {
  const b = await player();
  try {
    await b.evaluate(() => {
      const card = document.querySelector('.player-upnext');
      card.hidden = false; // the last minutes of an episode with a next one
      card.querySelector('.upnext-title').textContent = 'S1 E2 · Lawnmower Dog';
    });
    const bar = await b.evaluate(() => document.querySelector('.player-seek').getBoundingClientRect().toJSON());
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: Math.round(bar.x + bar.width * 0.97), y: Math.round(bar.y + bar.height / 2) });
    await b.waitFor(() => !document.querySelector('.scrub-tip').hidden, { what: 'the seek preview' });
    await b.waitFor(() => getComputedStyle(document.querySelector('.player-upnext')).opacity === '0', { what: 'the card faded out' });
    const r = await b.evaluate(() => {
      const tip = document.querySelector('.scrub-tip').getBoundingClientRect(), card = document.querySelector('.player-upnext');
      const c = card.getBoundingClientRect(), cs = getComputedStyle(card);
      return { overlap: tip.right > c.left && tip.left < c.right && tip.bottom > c.top && tip.top < c.bottom, opacity: cs.opacity, events: cs.pointerEvents };
    });
    await shot(b, 'p2-seek-preview-and-up-next');
    assert.ok(r.overlap, 'at this spot the preview and the card share the screen (the case the family saw)');
    assert.deepEqual([r.opacity, r.events], ['0', 'none'], 'the card steps aside while the preview shows');
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: Math.round(bar.x + bar.width / 2), y: 300 });
    await b.waitFor(() => document.querySelector('.scrub-tip').hidden, { what: 'the preview gone' });
    await b.waitFor(() => getComputedStyle(document.querySelector('.player-upnext')).opacity === '1', { what: 'the card back' });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
