'use strict';
// #297 on the TV (docs/GET-AND-PLAY.md "December 28: the TV offers the quicker copy"). The TV app (apps/tv-web/www)
// runs whole in headless Chrome at the TV's page size, driven by real arrow and OK key presses.
// Run: LANG=en_US.UTF-8 TZ=UTC DBUS_SESSION_BUS_ADDRESS=disabled: node --test tests/d297_tv_quick_offer_browser.cjs.
// Skipped without Chrome or Chromium. CS_TV_SHOTS=<dir> also saves a screenshot of the offer.
// Q1  Get & play's copies crawl. After 45 s of waiting the title page shows "Taking a while — try 1080p" right after
//     Cancel, visible, while the focus stays on Cancel (a stray OK cancels nothing new and never takes the lower
//     copy). One Right reaches it; OK starts the quick copy, the offer goes and the focus is back on Cancel.
// The page's clock is moved on 50 s instead of waiting (Date.now only: the wait's 1.1 s polls run as they do).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, text, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const WWW = path.join(__dirname, '..', 'apps', 'tv-web', 'www');
const SHOTS = process.env.CS_TV_SHOTS || '';
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { player: player, nav: nav, lib: lib, show: show, entryFromTitle: entryFromTitle };\n';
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

const FILM = { kind: 'movie', id: 'tt7000297', title: 'Sandbox Film', year: 2020 };
const HASH = { 'Sandbox.2160p.A': 'a'.repeat(40), 'Sandbox.2160p.B': 'b'.repeat(40), 'Sandbox.1080p': 'e'.repeat(40) };
const rel = (title, tier) => ({ title, provider: 'local', torrent_url: null, magnet_url: 'magnet:?xt=urn:btih:' + HASH[title],
  availability: { level: 'good' }, tier, member_label: tier === '2160' ? '4K Ultra HD' : 'Full HD 1080p' });
const QUICK = rel('Sandbox.1080p', '1080');
const MEDIA = { id: 901, title: 'Sandbox Film (2020)', kind: 'video', rel_path: 'Sandbox Film (2020)', size: 40e9 };
const row = (hash, speed) => ({ hash, phase: 'downloading', label: 'Downloading', progress: 0.01, dlspeed: speed,
  stream: { media: MEDIA, ready: false, fraction: 0.001, opening: 5, held: false, need_bytes: 4e9 } });
const OFFER = 'Taking a while — try 1080p';

function answers() {
  const out = {
    ...files(),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: [], total: 0 },
    '/api/playback': [], '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] },
    [`/api/entertainment/title/movie/${FILM.id}`]: { ...FILM, overview: 'A sandbox film.' },
    [`/api/entertainment/releases/movie/${FILM.id}`]: { complete: true, sources: 2, choices: [], play_now: true,
      play_order: [rel('Sandbox.2160p.A', '2160'), rel('Sandbox.2160p.B', '2160'), QUICK], play_quick: QUICK },
    '/api/torrents/from-result': (r) => ({ joined: false, info_hash: HASH[r.body.title] }),
    // Every copy crawls at ~100 KiB/s, far from its opening: the wait is slow.
    [`/api/entertainment/availability/movie/${FILM.id}`]: (r) => {
      const asked = decodeURIComponent((/hashes=([^&]*)/.exec(r.query) || [])[1] || '').split(',');
      return { downloads: asked.filter(Boolean).map((h) => row(h, 100 * 1024)), local: [], fakes: [] };
    },
  };
  for (const h of Object.values(HASH)) for (const v of ['cancel', 'keep', 'resume']) out[`/api/torrents/${h}/${v}`] = reply(204, null);
  return out;
}
// Primitives only (a failing assert on a DOM object renders the whole page).
const actions = (b) => b.evaluate(() => {
  const clean = (x) => x.textContent.replace(/\s+/g, ' ').trim();
  const btns = [...document.querySelectorAll('.t-actions .btn')];
  const offer = btns.find((x) => /Taking a while/.test(x.textContent));
  const box = offer && offer.getBoundingClientRect();
  return { buttons: btns.map(clean), focused: btns.filter((x) => x.classList.contains('is-focus')).map(clean).join('|'),
    seen: !!box && box.width > 0 && box.height > 0 && box.bottom <= innerHeight && box.right <= innerWidth };
});
const added = (b) => b.requests.filter((r) => /from-result$/.test(r.path)).map((r) => r.body.title);

test('Q1 (#297): the slow wait offers the quicker copy; the focus stays on Cancel and one Right reaches it', { skip, timeout: 90000 }, async () => {
  const b = await launch({ answers: answers(), staticDir: WWW, viewport: { width: 1920, height: 1080 },
    storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }), 'cs-tv:rights:viewer': '1' } });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => window.__tvHarness && window.__tvHarness.lib.loadedAt > 0 && !window.__tvHarness.lib.loading, { what: 'the TV app to load its library' });
    await b.evaluate((t) => { const H = window.__tvHarness; H.show('title', { entry: H.entryFromTitle(t) }); }, FILM);
    await b.waitFor(() => [...document.querySelectorAll('.btn.primary')].some((el) => /Get & play/.test(el.textContent)), { what: 'Get & play on the title page' });
    await b.evaluate(() => [...document.querySelectorAll('.btn.primary')].find((el) => /Get & play/.test(el.textContent))._activate());
    await b.waitFor(() => [...document.querySelectorAll('.t-actions .btn')].some((el) => /^Cancel$/.test(el.textContent.trim())), { what: 'the wait with Cancel' });
    const early = await actions(b);
    assert.ok(!early.buttons.includes(OFFER), `no offer at the start (${early.buttons.join(', ')})`);
    assert.equal(early.focused, 'Cancel');
    // The wait's clock starts once its first copy is added; its first availability ask comes after that (moved on
    // before, the 45 s would count from the moved clock and never pass).
    await new Promise((done, fail) => {
      const hit = () => b.requests.some((r) => /\/availability\//.test(r.path));
      if (hit()) return done();
      const push = b.requests.push.bind(b.requests);
      const timer = setTimeout(() => { b.requests.push = push; fail(new Error('no availability ask within 15 s')); }, 15000);
      b.requests.push = (...xs) => { const n = push(...xs); if (hit()) { clearTimeout(timer); b.requests.push = push; done(); } return n; };
    });
    await b.evaluate(() => { const real = Date.now.bind(Date), t0 = real(); Date.now = () => t0 + 50000 + (real() - t0); return true; });
    await b.waitFor(() => [...document.querySelectorAll('.t-actions .btn')].some((el) => /Taking a while/.test(el.textContent)), { what: 'the offer after 45 s' });
    if (SHOTS) {
      fs.mkdirSync(SHOTS, { recursive: true });
      const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
      fs.writeFileSync(path.join(SHOTS, 'd297-offer.png'), Buffer.from(data, 'base64'));
    }
    const shown = await actions(b);
    assert.equal(shown.buttons[0], 'Cancel');
    assert.equal(shown.buttons[1], OFFER, 'right after Cancel, naming the quality it plays');
    assert.ok(shown.seen, 'the offer is on screen');
    assert.equal(shown.focused, 'Cancel', 'the focus stays on Cancel when the offer appears');
    assert.ok(!added(b).includes('Sandbox.1080p'), 'it never starts by itself');
    await b.key('ArrowRight');
    assert.equal((await actions(b)).focused, OFFER, 'one Right reaches it');
    await b.key('Enter');
    await b.waitFor(() => !/Taking a while/.test(document.querySelector('.t-actions').textContent), { what: 'the offer to go once taken' });
    assert.ok(added(b).includes('Sandbox.1080p'), `OK starts the quicker copy (added ${added(b).join(', ')})`);
    assert.equal((await actions(b)).focused, 'Cancel', 'the focus is back on Cancel');
    await b.waitFor(() => /Trying a quicker copy/.test(document.querySelector('.t-note').textContent), { what: 'the note to say so' });
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } catch (e) { // what the page was doing (primitives only)
    const page = await b.evaluate(() => ({ note: (document.querySelector('.t-note') || {}).textContent || '(no note)',
      btns: [...document.querySelectorAll('.btn')].map((x) => x.textContent.replace(/\s+/g, ' ').trim()).slice(0, 12).join(', '),
      screen: (document.querySelector('main, #app, body').className || '') + ' ' + location.href })).catch((x) => ({ note: 'evaluate failed: ' + x.message }));
    const asked = b.requests.filter((r) => r.path.startsWith('/api/')).slice(-12).map((r) => r.method + ' ' + r.path + r.query);
    e.message += ' | note: ' + page.note + ' | buttons: ' + page.btns + ' | screen: ' + page.screen + ' | added: ' + added(b).join(', ')
      + ' | unanswered: ' + b.unanswered.join(', ') + ' | errors: ' + JSON.stringify(await b.errors().catch(() => [])) + ' | last asks: ' + asked.join(' ; ');
    throw e;
  } finally {
    await b.close();
  }
});
