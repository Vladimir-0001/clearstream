'use strict';
// Day 41 round 2 (review of #625): at 1920x1080 the TV's Up next card cut all three of its labels ("Get & play S2 E4"
// needs 287 px and got 179) and the end card's Close sat 297 px outside its panel. Layout, so a fake DOM can't see
// it: the TV app (apps/tv-web/www) runs whole in headless Chrome at the projector's page size, an episode whose next
// one is missing plays to its end, and every button of each card is measured. apps/tv-web/README.md "Day 41: round 2".
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_tv_cards_fit_browser.cjs. Skipped without Chrome or Chromium.
// CS_TV_SHOTS=<dir> also saves a screenshot of each card.
// F1  Up next (Get & play, Skip to, Watch credits): every label whole, every button inside the card, the card on screen.
// F2  The end card (Get & play, Skip to, Watch again, Close): the same, and the arrows reach every one of its buttons.
// F3  Round 3: a 200-character episode title in the heading: Up next and the end card stay whole on screen.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const WWW = path.join(__dirname, '..', 'apps', 'tv-web', 'www');
const SHOTS = process.env.CS_TV_SHOTS || '';
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { player: player, nav: nav, lib: lib };\n';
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

// S2 E3 and S2 E7 are here; S2 E4 isn't (the review's case: Get & play S2 E4, or Skip to S2 E7).
const TITLE = { id: 'tt7000041', title: 'Sandbox Show' };
const EP = (e) => ({ season: 2, episodes: [e], media: { id: 40 + e, title: `Sandbox Show S02E0${e}`, kind: 'video',
  rel_path: `Sandbox Show/Season 02/Sandbox Show S02E0${e}.mkv`, size: 1 } });
const SHOW = { kind: 'series', name: 'Sandbox Show', title: TITLE, files: [EP(3), EP(7)] };
const DURATION = 1320;
const INFO = { mode: 'remux', duration: DURATION, audio: [], convertible: false, downloading: null };
const DISPLAY = { kind: 'series', title: 'Sandbox Show', title_id: TITLE.id, subtitle: 'S2 · E3', season: 2, episode: 3,
  next: { media_id: 47, season: 2, episode: 7, last: 7, title: 'Sandbox Show', subtitle: 'S2 · E7' },
  next_status: { season: 2, episode: 4, title: 'The Long Way Round', state: 'missing', media_id: null, progress: null } };
const never = () => new Promise(() => {});
const PLAYLIST = '#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:4.0,\nseg0.ts\n';

async function tvAtEnd(heading) {
  const display = heading ? { ...DISPLAY, next_status: { ...DISPLAY.next_status, title: heading } } : DISPLAY;
  const answers = {
    ...files(),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: [SHOW], total: 1 },
    '/api/playback': [], '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] },
  };
  for (const ep of SHOW.files) {
    const id = ep.media.id;
    answers[`/api/media/${id}/playback-info`] = INFO;
    answers[`/api/media/${id}/subtitles`] = [];
    answers[`/api/media/${id}/display`] = display;
    // The credits are known (a { start: null } answer is asked again until the server knows: 9e9c8d123), so Up next
    // shows when they start, as on a real episode.
    answers[`/api/media/${id}/credits`] = { start: DURATION - 60 };
    answers[`/api/media/${id}/hls`] = { session: `s${id}`, playlist: `/api/media/hls/s${id}/index.m3u8`, start: 0, timeline: 'event' };
    answers[`/api/media/hls/s${id}/index.m3u8`] = text(PLAYLIST, 'application/vnd.apple.mpegurl');
    answers[`/api/media/hls/s${id}/seg0.ts`] = never;
    answers[`/api/playback/${id}`] = { position: 0, duration: 0 };
  }
  const b = await launch({ answers, staticDir: WWW, viewport: { width: 1920, height: 1080 },
    storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }) } });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => window.__tvHarness && window.__tvHarness.lib.byMedia && window.__tvHarness.lib.byMedia[43], { what: 'the TV app to load its library' });
    await b.evaluate(() => { const H = window.__tvHarness, g = H.lib.byMedia[43]; H.player.open({ media: g.files[0].media, group: g }); });
    await b.waitFor(() => { const n = document.querySelector('.player .osd-btn.next'); return n && !n.classList.contains('hidden'); },
      { what: "the episode's /display to name the missing S2 E4" });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

// The fragment never arrives, so the picture is moved by hand: the video reports a time (and playing) and says so.
const playAt = (b, t, ended = false) => b.evaluate(([at, end]) => {
  const v = document.querySelector('.player video');
  for (const [k, val] of Object.entries({ currentTime: at, duration: 1320, paused: end, ended: end, readyState: 4 })) {
    Object.defineProperty(v, k, { configurable: true, get: () => val, set: () => {} });
  }
  v.dispatchEvent(new Event(end ? 'ended' : 'timeupdate'));
  return true;
}, [t, ended]);

// The credits: the player sets up its load on its own clock, so the time is reported until Up next shows.
async function creditsUp(b) {
  const until = Date.now() + 15000;
  for (;;) {
    await playAt(b, DURATION - 20);
    await frames(b);
    if (await b.evaluate(() => !document.querySelector('.upnext').classList.contains('hidden'))) return;
    assert.ok(Date.now() < until, 'Up next shows at the credits');
  }
}
// Each shown button of the card: its label, whether the label is whole, whether the button is inside the card.
const measure = (sel) => {
  const card = document.querySelector(sel);
  if (!card || card.classList.contains('hidden')) return null;
  const c = card.getBoundingClientRect();
  const inside = (r, o) => r.left >= o.left - 0.5 && r.right <= o.right + 0.5 && r.top >= o.top - 0.5 && r.bottom <= o.bottom + 0.5;
  return {
    card: { left: c.left, top: c.top, right: c.right, bottom: c.bottom },
    onScreen: c.left >= 0 && c.top >= 0 && c.right <= innerWidth && c.bottom <= innerHeight,
    buttons: [...card.querySelectorAll('.btn')].map((el) => {
      const r = el.getBoundingClientRect(), span = el.querySelector('span:last-child'), s = span.getBoundingClientRect();
      return { name: el.textContent.replace(/\s+/g, ' ').trim(), width: Math.round(r.width), labelWidth: Math.round(span.scrollWidth),
        whole: el.scrollWidth <= el.clientWidth + 0.5 && inside(s, r), insideCard: inside(r, c) };
    }),
  };
};
function assertFits(m, names, what) {
  assert.ok(m, `${what} shows`);
  assert.deepEqual(m.buttons.map((x) => x.name), names, `${what}'s buttons`);
  assert.ok(m.onScreen, `${what} is on the 1920x1080 screen: ${JSON.stringify(m.card)}`);
  for (const x of m.buttons) {
    assert.ok(x.whole, `${what}: "${x.name}" is cut (label ${x.labelWidth} px, button ${x.width} px)`);
    assert.ok(x.insideCard, `${what}: "${x.name}" sits outside the card ${JSON.stringify(m.card)}`);
  }
}
async function shot(b, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(SHOTS, `${name}.png`), Buffer.from(data, 'base64'));
}
const frames = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))));
const focusedName = (b) => b.evaluate(() => { const el = [...document.querySelectorAll('.is-focus')].pop(); return el ? el.textContent.replace(/\s+/g, ' ').trim() : null; });

test('F1: Up next for a missing episode fits its card at 1920x1080', { skip, timeout: 60000 }, async () => {
  const b = await tvAtEnd();
  try {
    await creditsUp(b);
    await frames(b);
    await shot(b, 'upnext');
    assertFits(await b.evaluate(measure, '.upnext'), ['Get & play S2 E4', 'Skip to S2 E7', 'Watch credits'], 'Up next');
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
});

test('F2: the end card fits its panel and the arrows reach all four buttons', { skip, timeout: 60000 }, async () => {
  const b = await tvAtEnd();
  try {
    await creditsUp(b);
    await b.evaluate(() => [...document.querySelectorAll('.upnext .btn')].find((el) => /Watch credits/.test(el.textContent))._activate());
    await playAt(b, DURATION, true);
    await b.waitFor(() => !document.querySelector('.end-card').classList.contains('hidden'), { what: 'the end card' });
    await frames(b);
    await shot(b, 'end-card');
    const names = ['Get & play S2 E4', 'Skip to S2 E7', 'Watch again', 'Close'];
    assertFits(await b.evaluate(measure, '.end-card'), names, 'The end card');
    // The wrapped row is still one D-pad group: from the first button, the arrows reach each of the others.
    await b.evaluate(() => { const H = window.__tvHarness; document.querySelectorAll('.is-focus').forEach((el) => el.classList.remove('is-focus')); const first = document.querySelector('.end-card .btn'); first.classList.add('is-focus'); H.nav.current = first; });
    const reached = new Set([await focusedName(b)]);
    for (const k of ['ArrowRight', 'ArrowDown', 'ArrowLeft', 'ArrowUp', 'ArrowRight', 'ArrowDown', 'ArrowRight', 'ArrowLeft']) {
      await b.key(k);
      await frames(b);
      reached.add(await focusedName(b));
    }
    for (const n of names) assert.ok(reached.has(n), `the arrows reach "${n}" (reached ${[...reached].join(', ')})`);
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
});

test('F3: a 200-character episode title keeps Up next and the end card on screen', { skip, timeout: 60000 }, async () => {
  const b = await tvAtEnd('The Very Long Way Round '.repeat(9).slice(0, 200));
  try {
    await creditsUp(b);
    await frames(b);
    const heading = (sel) => b.evaluate((s) => { const h = document.querySelector(s + ' h3'); return { text: h.textContent, height: h.getBoundingClientRect().height }; }, sel);
    assert.ok((await heading('.upnext')).text.length > 200, 'the heading has the long title');
    assertFits(await b.evaluate(measure, '.upnext'), ['Get & play S2 E4', 'Skip to S2 E7', 'Watch credits'], 'Up next');
    assert.ok((await heading('.upnext')).height <= 2 * 36 * 1.3, 'the heading is two lines at most');
    await b.evaluate(() => [...document.querySelectorAll('.upnext .btn')].find((el) => /Watch credits/.test(el.textContent))._activate());
    await playAt(b, DURATION, true);
    await b.waitFor(() => !document.querySelector('.end-card').classList.contains('hidden'), { what: 'the end card' });
    await frames(b);
    await shot(b, 'end-card-long');
    assertFits(await b.evaluate(measure, '.end-card'), ['Get & play S2 E4', 'Skip to S2 E7', 'Watch again', 'Close'], 'The end card');
    assert.ok((await heading('.end-card')).height <= 2 * 36 * 1.3, "the end card's heading is two lines at most");
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
});
