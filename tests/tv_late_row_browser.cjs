'use strict';
// A late row on TV Home (apps/tv-web/README.md "Day 42: a late row never moves the remote", bugfinder #128).
// The TV app (apps/tv-web/www) runs whole in headless Chrome at 1920x1080 and is driven with the remote's keys only.
// Home keeps the focused row at the top of its rows, so a row above it is off the screen. Back on Home from a title page,
// the saved places (GET /api/playback) can answer late and add a Continue watching row above the focused New card. The
// rows slid it out of sight (a 0.3 s flash), yet Up (toward the tab bar and Search) went to that unseen Continue card,
// and OK played the film. Now the rows move without a slide, and Up passes over a row that came after the focus came into
// its row; Down from the tab bar still reaches it, and a row that was there when the person moved down from it is still
// where Up goes.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/tv_late_row_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const WWW = path.join(__dirname, '..', 'apps', 'tv-web', 'www');
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { nav: nav };\n';
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2' };

function files() {
  const out = {};
  const walk = (dir) => {
    for (const name of fs.readdirSync(dir)) {
      const full = path.join(dir, name);
      if (fs.statSync(full).isDirectory()) { walk(full); continue; }
      const route = '/' + path.relative(WWW, full).split(path.sep).join('/');
      if (route === '/index.html') continue;
      let body = fs.readFileSync(full);
      if (route === '/js/app.js') {
        const app = body.toString('utf8');
        assert.equal(app.split(BOOT_MARKER).length, 2, 'app.js has the boot marker once');
        body = Buffer.from(app.replace(BOOT_MARKER, HOOK + BOOT_MARKER));
      }
      out[route] = text(body, TYPES[path.extname(full)] || 'application/octet-stream');
    }
  };
  walk(WWW);
  return out;
}

const film = (id, name) => ({ kind: 'movie', name, key: 'k' + id, title: { id: 'tt' + id, kind: 'movie', title: name },
  files: [{ media: { id, title: name, kind: 'video', rel_path: `${name}/${name}.mkv`, size: 1, mtime: 1 } }] });
const FILM = film(11, 'Sandbox Film');
const LIBRARY = [FILM, film(12, 'Other One'), film(13, 'Other Two'), film(14, 'Other Three')];
const DISPLAY = { kind: 'movie', title: 'Sandbox Film', subtitle: null, next: null };
const PLACE = { media: FILM.files[0].media, position: 1535, duration: 7000, played_at: Date.now() / 1000, display: DISPLAY };

// Home with four films in New and no saved places. `late.hold()` makes the next saved-places asks wait (they then answer
// with the film's place); `late.asked` settles when one is waiting, `late.release()` answers it.
async function tv() {
  let place = false, gate = null, asked = null;
  const late = {
    hold() { place = true; let r; asked = new Promise((ok) => { r = ok; }); late.asked = asked; late.arrived = r;
      gate = new Promise((ok) => { late.release = ok; }); },
  };
  const answers = {
    ...files(),
    '/static/episodes.js': text(fs.readFileSync(path.join(__dirname, '../app/static/episodes.js')), 'text/javascript'),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: LIBRARY, total: LIBRARY.length },
    '/api/playback': async () => { if (gate) { late.arrived(); await gate; } return place ? [PLACE] : []; },
    '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] }, '/api/playback/next-up': [],
    '/api/entertainment/title/movie/tt11': { id: 'tt11', kind: 'movie', title: 'Sandbox Film' },
    '/api/media/11/playback-info': { mode: 'transcode', duration: 7000, audio: [{ language: 'eng', default: true }], convertible: false, downloading: null },
    '/api/media/11/subtitles': [], '/api/media/11/display': DISPLAY,
    '/api/playback/11': { position: 1535, duration: 7000 },
  };
  const b = await launch({ answers, staticDir: WWW, viewport: { width: 1920, height: 1080 },
    storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }) } });
  b.late = late;
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => { const el = window.__tvHarness && window.__tvHarness.nav.current; return !!el && !!el.closest('[data-row="new"]'); },
      { what: 'Home with the focus on New' });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}
const frames = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))));
// The focused element: its row (data-row, or 'tabs' outside Home's rows) and its label.
const where = () => {
  const el = window.__tvHarness.nav.current;
  if (!el) return null;
  const row = el.closest('[data-row]');
  return (row ? row.getAttribute('data-row') : 'tabs') + ': ' + (el.getAttribute('aria-label') || el.textContent.replace(/\s+/g, ' ').trim());
};
async function press(b, k) { await b.key(k); await frames(b); return b.evaluate(where); }

// Opens the film's title page from its New card, then Back to Home while Home's saved-places ask waits; the ask then
// answers with a Continue watching row, drawn above the focused New card.
async function lateRow(b) {
  assert.equal(await b.evaluate(where), 'new: Sandbox Film', 'Home opens on the New card');
  await b.key('Enter');
  await b.waitFor(() => { const s = document.querySelector('.screen.active'); return !!s && !s.classList.contains('home'); },
    { what: 'the title page' });
  b.late.hold();
  await b.key('Escape');
  await b.waitFor(() => { const s = document.querySelector('.screen.active'); return !!s && s.classList.contains('home'); },
    { what: 'Home again' });
  await b.late.asked;
  assert.equal(await b.evaluate(() => document.querySelectorAll('[data-row="continue"]').length), 0, 'no Continue row yet');
  assert.equal(await b.evaluate(where), 'new: Sandbox Film', 'Back puts the focus back on the New card');
  b.late.release();
  await b.waitFor(() => !!document.querySelector('[data-row="continue"] [aria-label^="Continue "]'), { what: 'the late Continue row' });
  await frames(b);
}
// Whether the person can see the Continue card: what is drawn at its middle point is the card (or inside it).
const continueShown = () => {
  const card = document.querySelector('[data-row="continue"] [aria-label^="Continue "]');
  const r = card.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return false;
  const top = document.elementFromPoint(x, y);
  return !!top && card.contains(top);
};

test('a Continue row that comes late above the focus: the focus stays, and Up goes where the screen said', { skip, timeout: 60000 }, async () => {
  const b = await tv();
  try {
    await lateRow(b);
    // The row is off the screen (above the focused row, which Home keeps at the top of its rows).
    assert.equal(await b.evaluate(continueShown), false, 'the late row is not on the screen');
    assert.equal(await b.evaluate(where), 'new: Sandbox Film', 'the late row leaves the focus on the New card');
    // Before: Up went to the unseen 'continue: Continue Sandbox Film', and OK there played the film.
    assert.equal(await press(b, 'ArrowUp'), 'tabs: Home', 'Up from the New card goes to the tab bar, as the screen showed');
    // The row is still there for the person: Down from the tab bar shows it and goes to it.
    assert.equal(await press(b, 'ArrowDown'), 'continue: Continue Sandbox Film', 'Down from the tab bar reaches the Continue row');
    await b.waitFor(continueShown, { what: 'the Continue row to slide into view' });
    // A row the person has seen and left downwards is where Up goes back to.
    assert.equal(await press(b, 'ArrowDown'), 'new: Sandbox Film');
    assert.equal(await press(b, 'ArrowUp'), 'continue: Continue Sandbox Film', 'Up returns to a row that was seen');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a late row: OK on the focused New card opens its title page, never plays', { skip, timeout: 60000 }, async () => {
  const b = await tv();
  try {
    await lateRow(b);
    await b.key('Enter');
    await b.waitFor(() => { const s = document.querySelector('.screen.active'); return !!s && !s.classList.contains('home'); },
      { what: 'the title page' });
    assert.equal(await b.evaluate(() => document.querySelector('.screen.active').classList.contains('player')), false, 'OK did not play');
    assert.equal(b.requests.filter((r) => r.path.endsWith('/hls')).length, 0, 'no stream was asked for');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
