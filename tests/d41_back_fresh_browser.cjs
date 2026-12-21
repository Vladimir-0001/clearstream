'use strict';
// Day 41, episodes team (docs/STREAMING.md "Day 41: Back shows what was just watched"), in real Chrome
// (tests/sheet_browser.js) with a real HLS film (ffmpeg's fMP4 segments, played by hls.js). On beta-202cff1, Back from
// an episode left the TV's title page and Home naming the one before it: the reads Back made raced the close's own PUT.
// The web app did the same: the player's close redraws Home's Continue row at once, from the list the page held (or
// one the NAS gave before the PUT landed), and nothing asked again once the NAS had the point.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_back_fresh_browser.cjs. Skipped without Chrome or ffmpeg.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome, reply } = require('./sheet_browser.js');

const haveFfmpeg = spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status === 0;
const skip = (!chrome() && 'no Chrome or Chromium') || (!haveFfmpeg && 'no ffmpeg');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const DURATION = 90;
const SAVED = 10;
const MEDIA = { id: 1, title: 'Fixture.Film.mkv', rel_path: 'Films/Fixture.Film.mkv', kind: 'video', size: 2e6, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true, downloading: null,
  audio: [{ codec: 'aac', channels: 1 }] };

// The film (a test pattern, a key frame every second, a tone), cut from a session's start as the NAS's remux does.
function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d41-'));
  const film = path.join(dir, 'film.mp4');
  const ff = (args) => execFileSync('ffmpeg', ['-v', 'error', '-y', ...args], { stdio: 'pipe' });
  ff(['-f', 'lavfi', '-i', `testsrc=size=160x90:rate=15:duration=${DURATION}`, '-f', 'lavfi', '-i', `sine=frequency=440:duration=${DURATION}`,
    '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-g', '15', '-keyint_min', '15', '-sc_threshold', '0', '-b:v', '60k',
    '-c:a', 'aac', '-b:a', '24k', '-shortest', film]);
  const cuts = new Map();
  const cut = (start) => {
    if (cuts.has(start)) return cuts.get(start);
    const out = path.join(dir, `s${start}`);
    fs.mkdirSync(out);
    ff(['-ss', String(start), '-i', film, '-c', 'copy', '-f', 'hls', '-hls_time', '4', '-hls_playlist_type', 'vod', '-hls_segment_type', 'fmp4',
      '-hls_fmp4_init_filename', 'init.mp4', '-hls_segment_filename', path.join(out, 'seg%d.m4s'), path.join(out, 'index.m3u8')]);
    cuts.set(start, out);
    return out;
  };
  return { cut, drop: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

// The NAS: one film under way at 0:10. Its watch point (and so its Continue watching row) changes only when a PUT is
// answered, and every PUT is held until the test lets them through: the close's save is still on its way when the
// player's close redraws Home, as on the beta.
function nas(files) {
  const point = { position: SAVED, duration: DURATION, updated_at: Date.now() / 1000 - 3600 };
  const held = [], puts = [];
  const bytes = (file, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw: fs.readFileSync(file), type });
  const row = () => ({ media: MEDIA, position: point.position, duration: DURATION, played_at: point.updated_at, updated_at: point.updated_at,
    display: { title: 'Fixture Film', kind: 'movie' } });
  const answers = new Proxy({
    '/api/playback': () => [row()],
    '/api/playback/next-up': [],
    '/api/media/1': MEDIA, '/api/media/1/playback-info': INFO,
    '/api/playback/1': (req) => {
      if (req.method !== 'PUT') return { ...point, server_time: Date.now() / 1000 };
      puts.push(req.body.position);
      return new Promise((resolve) => held.push(() => {
        if (req.body.observed_at >= point.updated_at) Object.assign(point, { position: req.body.position, updated_at: req.body.observed_at });
        resolve(reply(204));
      }));
    },
    '/api/media/1/hls': (req) => {
      const start = Math.floor(Number(new URLSearchParams(req.query).get('start')) || 0);
      files.cut(start);
      return { session: `s${start}`, playlist: `/api/media/hls/s${start}/index.m3u8`, start, timeline: 'vod' };
    },
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      const m = /^\/api\/media\/hls\/s(\d+)(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[2]) return reply(204); // the session's DELETE
      if (m[2] === 'stats') return {};
      const file = path.join(files.cut(Number(m[1])), m[2]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return bytes(file, m[2].endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : m[2].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, puts, point, release: () => held.splice(0).forEach((go) => go()) };
}

// Home's Continue watching: how far along its bar shows the film (the Resume surface's, else the row card's).
const shown = () => {
  const bars = [...document.querySelectorAll('#continue-shelf [style*="width"]')].map((e) => parseFloat(e.style.width)).filter(Number.isFinite);
  return bars.length ? Math.max(...bars) : null;
};

// Wait for `selector` to go `quiet` ms with no change. Round 10: an observer notes when it last moved and the poll
// reads it (no short timer; the timing lint). Round 11: the observer goes once it holds still, and on a timeout too.
// Round 12: taking it down has a time limit of its own, and its failure is swallowed, so a stalled page holds back
// neither waitFor's error nor the b.close() after it.
const UNWATCH_LIMIT = 1000;
async function holdStill(b, selector, { quiet = 500, timeout = 10000, what = `${selector} holding still` } = {}) {
  const unwatch = () => { window.__shelfWatch?.disconnect(); delete window.__shelfWatch; delete window.__shelfMoved; };
  try {
    await b.waitFor((sel, ms) => {
      if (!window.__shelfWatch) {
        window.__shelfMoved = performance.now();
        window.__shelfWatch = new MutationObserver(() => { window.__shelfMoved = performance.now(); });
        window.__shelfWatch.observe(document.querySelector(sel), { childList: true, subtree: true, attributes: true });
      }
      return performance.now() - window.__shelfMoved >= ms;
    }, { what, timeout }, selector, quiet);
  } finally {
    let timer;
    await Promise.race([b.evaluate(unwatch), new Promise((done) => { timer = setTimeout(done, UNWATCH_LIMIT); })])
      .catch(() => {})
      .finally(() => clearTimeout(timer));
  }
}

test('Back from the player: Home\'s Continue row shows the point just watched once the close\'s save lands', { skip, timeout: 120000 }, async () => {
  const files = fixture();
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .continuity-play'), { what: 'the Resume surface' });
    const before = await b.evaluate(shown);
    assert.ok(Math.abs(before - (100 * SAVED) / DURATION) < 1, `Home shows 0:10 of 1:30 (${before}%)`);
    // Round 3: a press while Home is still drawing its rows can land on a button that is replaced before the release
    // (load 9-13 lost about 1 click in 5; the player then never opened, where it opens 110-170 ms after a click that
    // lands). Click once the shelf has held still for 500 ms (holdStill, above).
    await holdStill(b, '#continue-shelf', { quiet: 500, timeout: 10000, what: 'Home\'s Continue row holding still' });
    assert.equal(await b.evaluate(() => '__shelfWatch' in window || '__shelfMoved' in window), false, 'the observer is gone');
    await b.click('#continue-shelf .continuity-play');
    await b.waitFor(() => document.querySelector('#player-dialog[open] video'), { what: 'the player' });
    await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true, awaitPromise: true });
    await b.waitFor(() => { const v = document.querySelector('#player-dialog video'); return v && !v.paused && v.currentTime > 14; },
      { what: 'the film playing 14 s on', timeout: 30000 });
    await b.key('Escape');
    await b.waitFor(() => !document.querySelector('#player-dialog').open, { what: 'the player closed' });
    await b.waitFor(() => document.querySelector('#continue-shelf .continuity-play'), { what: 'Home again' });
    await wait(500);
    assert.ok(server.puts.length >= 1, 'the close saved its point');
    const left = Math.max(...server.puts);
    assert.ok(left > SAVED + 10, `the point watched to: ${left}`);
    // The NAS answers the close's save now; Home must come to show it without another press.
    server.release();
    await wait(300);
    server.release(); // a save the first answer let through
    const want = (100 * server.point.position) / DURATION;
    assert.ok(server.point.position > SAVED + 10, `the NAS has the point: ${server.point.position}`);
    let now = null;
    for (let i = 0; i < 30 && !(Math.abs((now = await b.evaluate(shown)) - want) < 1); i++) await wait(100);
    assert.ok(Math.abs(now - want) < 1, `Home's Continue row shows ${now}% (the NAS has ${want.toFixed(1)}%): before, it stayed at the 0:10 the page held (${before.toFixed(1)}%)`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});

// Round 12 (the desk's probe on r11): a renderer that stalls past waitFor's deadline. waitFor rejected on time, but
// r11's cleanup evaluate had no limit, so the error (and the b.close() after it) waited for the page to wake.
test('holdStill: a stalled page holds back neither the timeout error nor the close', { skip: !chrome() && 'no Chrome or Chromium', timeout: 60000 }, async () => {
  const b = await launch({ timeout: 30000 });
  try {
    await b.open('#/home');
    // The page's main thread spins for 8 s, from 1 s on: the wait's evaluate stalls, then the cleanup's would too.
    await b.evaluate(() => { setTimeout(() => { const t = performance.now(); while (performance.now() - t < 8000); }, 1000); });
    const t0 = Date.now();
    await assert.rejects(holdStill(b, 'main', { quiet: 60000, timeout: 3000, what: 'a page that never holds still long enough' }),
      /timed out after 3000 ms waiting for a page that never holds still long enough/);
    const ms = Date.now() - t0;
    // At least the deadline plus the cleanup's limit (the page really stalled), and well before it wakes at about 9 s.
    assert.ok(ms >= 3000 + UNWATCH_LIMIT - 50, `the page stalled the cleanup (the error came at ${ms} ms)`);
    assert.ok(ms < 3000 + UNWATCH_LIMIT + 1500, `the error came at ${ms} ms, not once the page woke (r11: about 9,000 ms)`);
  } finally {
    const t1 = Date.now();
    await b.close();
    assert.ok(Date.now() - t1 < 8000, 'the close is not held back either');
  }
});
