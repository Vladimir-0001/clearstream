'use strict';
// Bugfinder #153 and #155 (the Hisense TV, 2026-12-25; apps/tv-web/README.md "December 25: a next episode that plays
// while it downloads" and "December 25: no copy found, read from the sofa"). The TV app (apps/tv-web/www) runs whole in
// headless Chrome at the TV's page size and the real cards are measured.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d153_tv_endcard_play_browser.cjs. Skipped without Chrome or Chromium.
// CS_TV_SHOTS=<dir> also saves a screenshot of each card.
// E1  #153: S1 E3 ends; S1 E4 is still downloading but this account may play what has arrived (the series page's Play
//     answer). The end card offers "Play S1 E4", focused, with the series page's words; Play opens S1 E4, and its bar
//     marks the part that has arrived. The card said "It plays here once it has finished" and focused Watch again.
// E2  #155: Get & play finds no copy. The answer is big and bright under the button (readable from the sofa), and
//     read out (role=status); it was the small grey note.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, text } = require('./sheet_browser.js');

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

// S1 E3 and S2 E1 are on the NAS; S1 E4 (media 14) is downloading, 40 % there, and the server names its file for this
// account (/display's next_status.media_id: the series page's Play opens it).
const TITLE = { id: 'tt7000153', title: 'Sandbox Show' };
const EP = (s, e, id) => ({ season: s, episodes: [e], media: { id, title: `Sandbox Show S0${s}E0${e}`, kind: 'video',
  rel_path: `Sandbox Show/Season 0${s}/Sandbox Show S0${s}E0${e}.mkv`, size: 1 } });
const SHOW = { kind: 'series', name: 'Sandbox Show', title: TITLE, files: [EP(1, 3, 13), EP(2, 1, 21)] };
const DURATION = 1320;
const ARRIVED = 528; // 40 % of S1 E4
const INFO = { mode: 'remux', duration: DURATION, audio: [], convertible: false, downloading: null };
const DISPLAY = { kind: 'series', title: 'Sandbox Show', title_id: TITLE.id, subtitle: 'S1 · E3', season: 1, episode: 3,
  next: { media_id: 21, season: 2, episode: 1, last: 1, title: 'Sandbox Show', subtitle: 'S2 · E1' },
  next_status: { season: 1, episode: 4, title: 'The Long Way Round', state: 'downloading', media_id: 14, progress: 0.4 } };
const never = () => new Promise(() => {});
const PLAYLIST = '#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:4.0,\nseg0.ts\n';

function baseAnswers() {
  return {
    ...files(),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: [SHOW], total: 1 },
    '/api/playback': [], '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] },
  };
}
function mediaAnswers(answers, id, info, display) {
  answers[`/api/media/${id}/playback-info`] = info;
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
const start = (answers, extra = {}) => launch({ answers, staticDir: WWW, viewport: { width: 1920, height: 1080 },
  storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }), ...extra } });

async function tvAtEnd() {
  const answers = baseAnswers();
  mediaAnswers(answers, 13, INFO, DISPLAY);
  mediaAnswers(answers, 21, INFO, { ...DISPLAY, subtitle: 'S2 · E1', season: 2, episode: 1, next: null, next_status: null });
  mediaAnswers(answers, 14, { ...INFO, downloading: { playable_seconds: ARRIVED, progress: 0.4 } },
    { ...DISPLAY, subtitle: 'S1 · E4', episode: 4, next_status: null });
  const b = await start(answers);
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => window.__tvHarness && window.__tvHarness.lib.byMedia && window.__tvHarness.lib.byMedia[13], { what: 'the TV app to load its library' });
    await b.evaluate(() => { const H = window.__tvHarness, g = H.lib.byMedia[13]; H.player.open({ media: g.files[0].media, group: g }); });
    await b.waitFor(() => { const n = document.querySelector('.player .osd-btn.next'); return n && !n.classList.contains('hidden'); },
      { what: "the episode's /display to name S1 E4" });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

// The fragment never arrives, so the picture is moved by hand: the video reports a time (and playing) and says so.
const playAt = (b, t, ended = false) => b.evaluate(([at, end, dur]) => {
  const v = document.querySelector('.player video');
  for (const [k, val] of Object.entries({ currentTime: at, duration: dur, paused: end, ended: end, readyState: 4 })) {
    Object.defineProperty(v, k, { configurable: true, get: () => val, set: () => {} });
  }
  v.dispatchEvent(new Event(end ? 'ended' : 'timeupdate'));
  return true;
}, [t, ended, DURATION]);
const frames = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))));
async function creditsUp(b) {
  const until = Date.now() + 15000;
  for (;;) {
    await playAt(b, DURATION - 20);
    await frames(b);
    if (await b.evaluate(() => !document.querySelector('.upnext').classList.contains('hidden'))) return;
    assert.ok(Date.now() < until, 'Up next shows at the credits');
  }
}
// Primitives only (a failing assert on a DOM object renders the whole page).
const card = (b, sel) => b.evaluate((s) => {
  const el = document.querySelector(s);
  if (!el || el.classList.contains('hidden')) return null;
  const clean = (x) => x.textContent.replace(/\s+/g, ' ').trim();
  const words = el.querySelector('p.words');
  const focused = [...el.querySelectorAll('.btn')].filter((x) => x.classList.contains('is-focus')).map(clean);
  return { buttons: [...el.querySelectorAll('.btn')].map(clean), words: words ? clean(words) : '', focused: focused.join('|') };
}, sel);
async function shot(b, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(SHOTS, `${name}.png`), Buffer.from(data, 'base64'));
}

test('E1 (#153): the end card offers Play for a next episode that plays while it downloads, focused', { skip, timeout: 60000 }, async () => {
  const b = await tvAtEnd();
  try {
    await creditsUp(b);
    await shot(b, 'd153-upnext');
    const up = await card(b, '.upnext');
    assert.equal(up.buttons[0], 'Play S1 E4', `Up next leads with Play (it has ${up.buttons.join(', ')})`);
    await b.evaluate(() => [...document.querySelectorAll('.upnext .btn')].find((el) => /Watch credits/.test(el.textContent))._activate());
    await playAt(b, DURATION, true);
    await b.waitFor(() => !document.querySelector('.end-card').classList.contains('hidden'), { what: 'the end card' });
    await frames(b);
    await shot(b, 'd153-end-card');
    const end = await card(b, '.end-card');
    assert.deepEqual(end.buttons, ['Play S1 E4', 'Skip to S2 E1', 'Watch again', 'Close'], "the end card's buttons");
    assert.equal(end.focused, 'Play S1 E4', 'Play has the focus: one OK plays it');
    assert.match(end.words, /You can watch what has downloaded so far/, 'the series page\'s words, not "plays here once it has finished"');
    assert.doesNotMatch(end.words, /once it has finished/, 'no "once it has finished"');
    // OK on Play opens S1 E4, and its bar marks the 40 % that has arrived.
    await b.evaluate(() => document.querySelector('.end-card .btn.is-focus')._activate());
    await b.waitFor(() => { const sub = document.querySelector('.player .osd-top .sub'); return !!sub && /S1 ·? ?E4/.test(sub.textContent); },
      { what: 'the player to open S1 E4' });
    const have = async () => {
      await playAt(b, 30);
      await frames(b);
      return b.evaluate(() => { const el = document.querySelector('.scrub .have'), bar = el && el.parentElement.getBoundingClientRect();
        return el ? Math.round(1000 * el.getBoundingClientRect().width / bar.width) / 10 : -1; });
    };
    const until = Date.now() + 10000;
    let pct = await have();
    while (pct < 0 && Date.now() < until) pct = await have();
    assert.ok(pct > 38 && pct < 42, `the bar marks 40 % arrived (it marks ${pct} %)`);
    await shot(b, 'd153-playing-download');
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
});

test('E2 (#155): "No copy found" is readable from the sofa', { skip, timeout: 60000 }, async () => {
  const FILM = { kind: 'movie', id: 'tt7000155', title: 'Nowhere Film', year: 2020 };
  const answers = baseAnswers();
  answers[`/api/entertainment/title/movie/${FILM.id}`] = { ...FILM, overview: 'A film with no copy anywhere.' };
  answers[`/api/entertainment/releases/movie/${FILM.id}`] = { complete: true, play_now: null, play_order: [], releases: [] };
  const b = await start(answers, { 'cs-tv:rights:viewer': '1' });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    await b.waitFor(() => window.__tvHarness && window.__tvHarness.lib.byMedia && window.__tvHarness.lib.byMedia[13], { what: 'the TV app to load its library' });
    await b.evaluate((t) => { const H = window.__tvHarness; H.show('title', { entry: H.entryFromTitle(t) }); }, FILM);
    await b.waitFor(() => [...document.querySelectorAll('.btn.primary')].some((el) => /Get & play/.test(el.textContent)), { what: 'Get & play on the title page' });
    await b.evaluate(() => [...document.querySelectorAll('.btn.primary')].find((el) => /Get & play/.test(el.textContent))._activate());
    await b.waitFor(() => { const n = document.querySelector('.t-note'); return n && /No copy found/.test(n.textContent); }, { what: 'the no-copy answer' });
    await frames(b);
    await shot(b, 'd155-no-copy');
    const note = await b.evaluate(() => {
      const n = [...document.querySelectorAll('.t-note')].find((x) => /No copy found/.test(x.textContent)), cs = getComputedStyle(n);
      const rgb = cs.color.match(/\d+/g).map(Number);
      return { text: n.textContent.trim(), size: parseFloat(cs.fontSize), light: Math.round((rgb[0] + rgb[1] + rgb[2]) / 3), role: n.getAttribute('role') || '' };
    });
    assert.equal(note.text, 'No copy found right now. Try again later.');
    assert.ok(note.size >= 34, `the answer is sofa-sized (font ${note.size} px)`);
    assert.ok(note.light >= 220, `the answer is bright, not dim grey (mean channel ${note.light})`);
    assert.equal(note.role, 'status', 'the answer is read out');
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
});
