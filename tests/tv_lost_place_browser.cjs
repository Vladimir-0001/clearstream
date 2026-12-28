'use strict';
// Lost place on the TV (apps/tv-web/README.md "Unknown place"; the phone's: docs/PHONE-REOPEN.md "Unknown place").
// The TV app (apps/tv-web/www) runs whole in headless Chrome at 1920x1080 and is driven with the remote's keys only.
// A cold open from Home's Continue watching card asks the NAS for the saved place (GET /api/playback/ID). When that ask
// failed (a busy 503, a 500, a dropped connection), the player took it as no place: it started at 0:00 and, on Back,
// told the NAS 0:00 for a film saved at 30:00 (a run of ~30 s from there is a start over: app/routers/playback.py
// _started_over, so the 30:00 point was lost).
// Now a Continue card hands its own place to the player, which stands in at once if the ask fails; with no place shown
// first the ask is tried twice more, and if all three fail the player shows the phone's card (#827) with the remote: Play from the start (saves nothing), Try again, Close; Back closes.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/tv_lost_place_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, text, reply, DROP } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const WWW = path.join(__dirname, '..', 'apps', 'tv-web', 'www');
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { player: player, nav: nav, lib: lib, account: account };\n';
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

const ID = 11, SAVED = 1800, DURATION = 2640;
const MEDIA = { id: ID, title: 'Sandbox Film', kind: 'video', rel_path: 'Sandbox Film (2001)/Sandbox Film (2001).mkv', size: 1, mtime: 1 };
const FILM = { kind: 'movie', name: 'Sandbox Film', title: { id: 'tt0000003', title: 'Sandbox Film' }, files: [{ media: MEDIA }] };
const DISPLAY = { kind: 'movie', title: 'Sandbox Film', subtitle: null, next: null };
const INFO = { mode: 'transcode', duration: DURATION, audio: [{ language: 'eng', default: true }], convertible: false, downloading: null };
const PLAYLIST = '#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:4.0,\nseg0.ts\n';
const never = () => new Promise(() => {});

// `ask(n)`: the answer to the n-th GET of the saved place (1-based): a reply, DROP, or 'point' (the saved point).
// `over`: answers that replace the defaults (the NAS fully down: the player's other asks fail too).
async function tv(ask, over = {}) {
  const gets = [], puts = [], hls = [];
  let b = {};
  const point = { position: SAVED, duration: DURATION };
  const answers = {
    ...files(),
    '/static/episodes.js': text(fs.readFileSync(path.join(__dirname, '../app/static/episodes.js')), 'text/javascript'),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: [FILM], total: 1 },
    '/api/playback': [{ media: MEDIA, position: SAVED, duration: DURATION, played_at: Date.now() / 1000 - 86400, display: DISPLAY }],
    '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] }, '/api/playback/next-up': [],
    [`/api/media/${ID}/playback-info`]: INFO,
    [`/api/media/${ID}/subtitles`]: [],
    [`/api/media/${ID}/display`]: DISPLAY,
    [`/api/media/${ID}/hls`]: (req) => { hls.push(Number(new URLSearchParams(req.query).get('start'))); return { session: 's1', playlist: '/api/media/hls/s1/index.m3u8', start: 0, timeline: 'event' }; },
    '/api/media/hls/s1/index.m3u8': () => text(PLAYLIST, 'application/vnd.apple.mpegurl'),
    '/api/media/hls/s1/seg0.ts': never,
    [`/api/playback/${ID}`]: (req) => {
      if (req.method === 'PUT') { puts.push(req.body); return {}; }
      gets.push(Date.now());
      const got = (b.ask || ask)(gets.length);
      return got === 'point' ? { ...point, server_time: Date.now() / 1000 } : got;
    },
    ...over,
  };
  b = await launch({ answers, staticDir: WWW, viewport: { width: 1920, height: 1080 },
    storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }) } });
  Object.assign(b, { gets, puts, hls });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => !!document.querySelector('[aria-label^="Continue "]'), { what: 'Home’s Continue watching card' });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}
const frames = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))));
const focused = () => { const els = [...document.querySelectorAll('.is-focus')]; const el = els[els.length - 1];
  return el ? (el.getAttribute('aria-label') || el.textContent.replace(/\s+/g, ' ').trim()) : null; };
async function press(b, k) { await b.key(k); await frames(b); return b.evaluate(focused); }

module.exports = { tv, press, frames, focused, ID, SAVED };

const busy = () => reply(503, { detail: 'busy' }, [{ name: 'Retry-After', value: '1' }]);
const broken = () => reply(500, { detail: 'Internal Server Error' });
const settle = () => new Promise((r) => setTimeout(r, 1500)); // time for a PUT or an ask that mustn't come
const CARD = 'Couldn’t find where you left off Your place is kept. Try again in a moment, or play from the start. ' +
  'Play from the start Try again Close';
const card = () => { const m = document.querySelector('.modal'); return m ? m.innerText.replace(/\s+/g, ' ').trim() : null; };
const resumeKeys = () => Object.keys(localStorage).filter((k) => k.includes('resume:'));
// Waits on the test's own records (asks, PUTs), a page round trip at a time.
async function until(b, cond, what, ms = 15000) {
  const end = Date.now() + ms;
  while (!cond()) {
    if (Date.now() > end) throw new Error('timed out waiting for ' + what);
    await frames(b);
  }
}
// A start with no place shown first (a library or search card, Who's watching's pending play): no `seen`.
const openBare = (b) => b.evaluate((media, display) => { window.__tvHarness.player.open({ media, group: null, display }); return true; }, MEDIA, DISPLAY);
const cardUp = (b) => b.waitFor(() => { const m = document.querySelector('.modal'); return !!m && m.innerText.includes('left off'); },
  { what: 'the lost-place card', timeout: 15000 });
const closed = (b) => b.waitFor(() => !window.__tvHarness.player.active && !document.querySelector('.modal'), { what: 'the player to close' });

test('Continue card, saved-place ask busy: the card’s own place at once, never 0:00 saved over 30:00', { skip, timeout: 60000 }, async () => {
  const b = await tv(busy);
  try {
    assert.equal(await b.evaluate(focused), 'Continue Sandbox Film');
    await press(b, 'Enter');
    await until(b, () => b.hls.length > 0, 'the stream ask');
    const asks = b.gets.length, start = b.hls.slice(), shown = await b.evaluate(card);
    await settle();
    await press(b, 'Escape');
    await closed(b);
    await settle();
    // First, so that on the old player the failure shows the save that wrote 0:00 over the 30:00 place.
    assert.ok(b.puts.every((p) => p.position >= SAVED - 10), `never saved short of the place: ${JSON.stringify(b.puts)}`);
    assert.equal(asks, 1, 'no wait: the card’s place stands in');
    assert.deepEqual(start, [SAVED - 3], 'resumed where the card said');
    assert.equal(shown, null, 'no card: the place was known');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('a brief failure recovers: the second ask answers and the film resumes at 30:00', { skip, timeout: 60000 }, async () => {
  const b = await tv((n) => (n === 1 ? broken() : 'point'));
  try {
    await openBare(b);
    await until(b, () => b.hls.length > 0, 'the stream ask');
    assert.equal(b.gets.length, 2);
    assert.ok(b.gets[1] - b.gets[0] >= 400, 'a short pause before asking again');
    assert.deepEqual(b.hls, [SAVED - 3]);
    assert.equal(await b.evaluate(card), null);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

for (const [name, answer] of [['a busy 503', busy], ['a 500', broken], ['a dropped connection', () => DROP]]) {
  test(`no place known, ${name} three times: the card, focused for the remote; nothing played or saved`, { skip, timeout: 60000 }, async () => {
    const b = await tv(answer);
    try {
      await openBare(b);
      await cardUp(b);
      assert.equal(await b.evaluate(card), CARD);
      assert.equal(await b.evaluate(focused), 'Play from the start');
      assert.equal(b.gets.length, 3, 'asked three times');
      if (name === 'a 500') assert.ok(b.gets[1] - b.gets[0] >= 400 && b.gets[2] - b.gets[1] >= 900, '0.5 s, then 1 s');
      assert.deepEqual(b.hls, [], 'nothing started at 0:00');
      assert.equal(await b.evaluate(() => !!document.querySelector('.player .spinner:not(.hidden)')), false, 'no spinner left turning');
      // Back leaves the player, as Close does; nothing is told to the NAS.
      await press(b, 'Escape');
      await closed(b);
      await settle();
      assert.deepEqual(b.puts, []);
      assert.deepEqual(await b.evaluate(resumeKeys), []);
      assert.equal(b.gets.length, 3);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('Try again, once the NAS answers: resumes at 30:00', { skip, timeout: 60000 }, async () => {
  const b = await tv(busy);
  try {
    await openBare(b);
    await cardUp(b);
    assert.equal(await press(b, 'ArrowRight'), 'Try again');
    b.ask = () => 'point';
    await press(b, 'Enter');
    await until(b, () => b.hls.length > 0, 'the stream ask');
    assert.equal(b.gets.length, 4);
    assert.deepEqual(b.hls, [SAVED - 3]);
    assert.equal(await b.evaluate(card), null);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('Play from the start plays 0:00 and never saves over the kept place', { skip, timeout: 60000 }, async () => {
  const b = await tv(() => DROP);
  try {
    await openBare(b);
    await cardUp(b);
    await press(b, 'Enter');
    await until(b, () => b.hls.length > 0, 'the stream ask');
    assert.deepEqual(b.hls, [0]);
    assert.equal(b.gets.length, 3, 'no fourth ask');
    assert.equal(await b.evaluate(card), null);
    await settle();
    await press(b, 'Escape');
    await closed(b);
    await settle();
    assert.deepEqual(b.puts, [], 'nothing saved over 30:00');
    assert.deepEqual(await b.evaluate(resumeKeys), []);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('Close shuts the player and saves nothing', { skip, timeout: 60000 }, async () => {
  const b = await tv(broken);
  try {
    await openBare(b);
    await cardUp(b);
    await press(b, 'ArrowRight');
    assert.equal(await press(b, 'ArrowRight'), 'Close');
    await press(b, 'Enter');
    await closed(b);
    await settle();
    assert.deepEqual(b.puts, []);
    assert.equal(b.gets.length, 3);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

// Review round 1 (#835, the Roku's clash): with the NAS fully down the player's other asks fail too. The TV waits for
// both answers before it shows anything, so the card and an error never show together and the card's buttons still work:
// Play from the start goes on to the player's own NAS-drop wait (recover: "Reconnecting…", asked again quietly, day 22),
// the same as any start with the NAS down, and Back leaves it.
const shownNote = () => { const n = document.querySelector('.player-note'); return n && !n.classList.contains('hidden') ? n.textContent : null; };
const spinning = () => !!document.querySelector('.player .spinner:not(.hidden)');
test('NAS fully down: the card alone, then Play from the start reconnects like any start, and Back leaves', { skip, timeout: 60000 }, async () => {
  const down = () => DROP, streamAsks = [];
  const b = await tv(down, { [`/api/media/${ID}/playback-info`]: down, [`/api/media/${ID}/display`]: down,
    [`/api/media/${ID}/subtitles`]: down, [`/api/media/${ID}/hls`]: () => { streamAsks.push(1); return DROP; } });
  try {
    await openBare(b);
    await cardUp(b);
    assert.equal(await b.evaluate(card), CARD);
    assert.equal(await b.evaluate(shownNote), null, 'no error under the card');
    assert.equal(await b.evaluate(focused), 'Play from the start');
    await press(b, 'Enter');
    await b.waitFor(() => { const n = document.querySelector('.player-note'); return !!n && !n.classList.contains('hidden'); },
      { what: 'the player’s words', timeout: 20000 });
    assert.equal(await b.evaluate(card), null);
    assert.match(await b.evaluate(shownNote), /Reconnecting/, 'the NAS-drop wait, not a silent spinner');
    assert.ok(streamAsks.length >= 1, 'it did start: the film was asked for (dropped, so b.hls stays empty)');
    await press(b, 'Escape');
    await closed(b);
    await settle();
    assert.deepEqual(b.puts, []);
  } finally { await b.close(); }
});

test('the film refused (403) while the place can’t be read: the refusal only, no card later', { skip, timeout: 60000 }, async () => {
  const b = await tv(busy, { [`/api/media/${ID}/playback-info`]: () => reply(403, { detail: 'Not for this profile.' }) });
  try {
    await openBare(b);
    await b.waitFor(() => { const n = document.querySelector('.player-note'); return !!n && !n.classList.contains('hidden'); },
      { what: 'the refusal' });
    await new Promise((r) => setTimeout(r, 4500)); // past the retries (1 s + 1 s)
    assert.equal(await b.evaluate(shownNote), 'Not for this profile.');
    assert.equal(await b.evaluate(card), null, 'no card over the refusal');
    assert.equal(await b.evaluate(spinning), false);
    assert.deepEqual(b.hls, []);
    assert.deepEqual(b.puts, []);
  } finally { await b.close(); }
});

// Review round 1 (#837): a chosen start needs no place. Start over (the title page's, app.js `player.open({ ..., startAt:
// 0 })`) and Next (playNext: the button and the countdown's autoplay, `startAt: 0, episode: true`) never wait on the
// place's ask or show the card: a /api/playback blip stopped binge autoplay, and Play from the start then saved
// nothing for that viewing. One plain ask; the chosen 0:00 plays and its save lands, as on the phone (#827).
for (const [name, extra] of [['Start over', {}], ['Next (the countdown’s autoplay)', { episode: true, audio: null, subsOff: false, unattended: 1 }]]) {
  test(`${name}, the place’s ask failing: plays 0:00 at once, no card, and its save lands`, { skip, timeout: 60000 }, async () => {
    const b = await tv(() => DROP);
    try {
      await b.evaluate((media, display, more) => { window.__tvHarness.player.open({ media, group: null, display, startAt: 0, ...more }); return true; },
        MEDIA, DISPLAY, extra);
      await until(b, () => b.hls.length > 0, 'the stream ask');
      assert.deepEqual(b.hls, [0]);
      assert.equal(await b.evaluate(card), null, 'no card');
      await settle();
      assert.equal(b.gets.length, 1, 'one plain ask, no retries');
      assert.equal(await b.evaluate(card), null, 'no card later either');
      await press(b, 'Escape');
      await closed(b);
      await until(b, () => b.puts.length > 0, 'the save');
      assert.ok(b.puts.every((p) => p.position < 10), `the chosen start saved: ${JSON.stringify(b.puts)}`);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}
