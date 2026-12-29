'use strict';
// Day 47 follow-up on the TV (docs/STREAMING.md "Day 47: the TV at the listing's end"): tests/d47_edge_replay_browser.cjs's
// R1-R3 against the TV app (apps/tv-web/www), in real Chrome with the TV's own hls.js 1.6 playing real fMP4 segments
// (2 s each, as the NAS makes them) from a live EVENT playlist that stops growing at LISTED s. The TV keeps hls.js's
// default liveSyncDurationCount (3): its live-edge resync would jump back 3 segments, 6 s, where the web jumped 2 s.
// Run: LANG=en_US.UTF-8 TZ=UTC NODE_PATH=... node --test tests/d47_tv_edge_replay_browser.cjs. Skipped without Chrome or ffmpeg.
// Fail-before: CS_TV_WWW=<the base's apps/tv-web/www> runs the same test on another tree's TV app.
// R1  the engine away: the download far ahead (no wall near), the listing stands still
// R2  an ordinary slow download: the TV's own wall (playable_seconds - 2) holds it before the listing's end
// R3  the download no longer known: after the first answer the NAS answers as for a finished film (the wall lifts)
// Each: at the listing's end the element never seeks back, the picture stays still (no replay), the spinner or words
// show, and once the listing grows it plays on past the old end by itself.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const haveFfmpeg = spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status === 0;
const skip = (!chrome() && 'no Chrome or Chromium') || (!haveFfmpeg && 'no ffmpeg');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const WWW = process.env.CS_TV_WWW || path.join(__dirname, '..', 'apps', 'tv-web', 'www');
const BOOT_MARKER = '  // ---------- boot ----------';
const HOOK = '  window.__tvHarness = { player: player, nav: nav, lib: lib };\n';
const TYPES = { '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2' };
const DURATION = 60;
const LISTED = 16; // where the listing stands still, in film seconds (8 segments of 2 s)
const ID = 1;
const MEDIA = { id: ID, title: 'Fixture Film', kind: 'video', rel_path: 'Fixture Film/Fixture Film.mkv', size: 2e6, mtime: 1 };
const DISPLAY = { kind: 'movie', title: 'Fixture Film', subtitle: null, next: null };
const VIDEO = '.player video';

// Every write of the element's currentTime after the first frame, with who wrote it: hls.js's script or the app's.
const CAPTURE = `(() => {
  const d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'currentTime');
  window.__d47seeks = [];
  Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', { configurable: true, get() { return d.get.call(this); }, set(v) {
    const from = d.get.call(this), stack = String(new Error().stack || '').split('\\n').slice(2);
    const by = stack.find((l) => /hls[.a-z]*\\.js|app\\.js/.test(l)) || '';
    window.__d47seeks.push({ from, to: Number(v), by: /hls[.a-z]*\\.js/.test(by) ? 'hls.js' : /app\\.js/.test(by) ? 'app.js' : 'other',
      at: performance.now() });
    return d.set.call(this, v);
  } });
})();`;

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

function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d47tv-'));
  const film = path.join(dir, 'film.mp4');
  const ff = (args) => execFileSync('ffmpeg', ['-v', 'error', '-y', ...args], { stdio: 'pipe' });
  // 44.1 kHz AAC: a segment's last audio frame ends past its 2 s, so Chrome can play a few ms past the listing's end.
  ff(['-f', 'lavfi', '-i', `testsrc=size=160x90:rate=15:duration=${DURATION}`, '-f', 'lavfi', '-i', `sine=frequency=440:sample_rate=44100:duration=${DURATION}`,
    '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-g', '30', '-keyint_min', '30', '-sc_threshold', '0', '-b:v', '60k',
    '-c:a', 'aac', '-b:a', '24k', '-shortest', film]);
  const out = path.join(dir, 's0');
  fs.mkdirSync(out);
  ff(['-i', film, '-c', 'copy', '-f', 'hls', '-hls_time', '2', '-hls_playlist_type', 'vod', '-hls_segment_type', 'fmp4',
    '-hls_fmp4_init_filename', 'init.mp4', '-hls_segment_filename', path.join(out, 'seg%d.m4s'), path.join(out, 'index.m3u8')]);
  const lines = fs.readFileSync(path.join(out, 'index.m3u8'), 'utf8').split('\n');
  const head = [], segs = [];
  let end = 0;
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].startsWith('#EXTINF:')) {
      end += parseFloat(lines[i].slice(8));
      segs.push({ inf: lines[i], uri: lines[++i], end });
    } else if (!segs.length && lines[i] && !/^#EXT-X-(PLAYLIST-TYPE|ENDLIST)/.test(lines[i])) head.push(lines[i]);
  }
  const playlist = (upTo, ended) => [...head, '#EXT-X-PLAYLIST-TYPE:EVENT',
    ...segs.filter((s) => s.end <= upTo + 0.01).flatMap((s) => [s.inf, s.uri]), ...(ended ? ['#EXT-X-ENDLIST'] : []), ''].join('\n');
  return { dir: out, playlist, drop: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

function nas(film, state) {
  const asks = [];
  const bytes = (raw, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw, type });
  const target = {
    ...files(),
    '/static/episodes.js': text(fs.readFileSync(path.join(__dirname, '../app/static/episodes.js')), 'text/javascript'),
    '/api/auth/session': { authenticated: true, username: 'viewer', csrf_token: 'x' },
    '/api/library': { items: [{ kind: 'movie', name: 'Fixture Film', title: { id: 'fixture', title: 'Fixture Film' }, files: [{ media: MEDIA }] }], total: 1 },
    '/api/playback': [], '/api/entertainment/watchlist': [], '/api/entertainment/recommendations': { rows: [] }, '/api/playback/next-up': [],
    // R3: after the first answer the NAS no longer knows the download and answers as for a finished film.
    [`/api/media/${ID}/playback-info`]: () => ({ mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true,
      ...(state.lost && state.infoAsks++ ? {} : { downloading: { fraction: state.playable / DURATION, playable_seconds: state.playable } }),
      audio: [{ codec: 'aac', channels: 1 }] }),
    [`/api/media/${ID}/subtitles`]: [],
    [`/api/media/${ID}/display`]: DISPLAY,
    [`/api/media/${ID}/credits`]: {},
    [`/api/playback/${ID}`]: (req) => (req.method === 'PUT' ? reply(204) : { position: 0, duration: DURATION, updated_at: 1, server_time: Date.now() / 1000 }),
    [`/api/media/${ID}/hls`]: (req) => {
      asks.push(Math.floor(Number(new URLSearchParams(req.query).get('start')) || 0));
      return { session: 's0', playlist: '/api/media/hls/s0/index.m3u8', start: 0, timeline: 'event' };
    },
  };
  const answers = new Proxy(target, {
    get(t, route) {
      if (typeof route !== 'string' || route in t) return t[route];
      const m = /^\/api\/media\/hls\/s0(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[1]) return reply(204);
      if (m[1] === 'stats') return {};
      if (m[1] === 'index.m3u8') return bytes(Buffer.from(film.playlist(state.listed, state.ended)), 'application/vnd.apple.mpegurl');
      const file = path.join(film.dir, m[1]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return bytes(fs.readFileSync(file), m[1].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, asks };
}

async function atListingEnd({ playable, lost = false }) {
  const film = fixture();
  const state = { listed: LISTED, ended: false, playable, lost, infoAsks: 0 };
  const server = nas(film, state);
  const b = await launch({ answers: server.answers, staticDir: WWW, viewport: { width: 1920, height: 1080 }, timeout: 30000,
    storage: { 'cs-tv:who': JSON.stringify({ user: 'viewer', at: Date.now() }) } });
  const stage = (what) => console.error(`# stage ${what} ${Math.round(performance.now() / 1000)}s`);
  // A hung step must not leave Chrome open past the test's own timeout.
  const guard = setTimeout(() => { stage('guard: closing Chrome'); b.close().catch(() => 0); }, 170000);
  try {
    stage('launched');
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: CAPTURE });
    await b.send('Page.navigate', { url: 'http://clearstream.test/?launcher=android' });
    // The hook exists before the session does. Wait until the viewer's Home is ready to open a film.
    await b.waitFor(() => window.__tvHarness?.player && !!document.querySelector('.screen.home.active .card'),
      { what: 'the TV app to load its library and Home' });
    stage('app up');
    await b.evaluate((media, display) => { window.__tvHarness.player.open({ media, group: null, display, startAt: 0 }); return true; }, MEDIA, DISPLAY);
    await b.waitFor((sel) => document.querySelector(sel), { what: 'the player' }, VIDEO);
    stage('player shown');
    // Do not await play(): its promise stays open until the element has data.
    await b.send('Runtime.evaluate', { expression: `(() => { const v = document.querySelector(${JSON.stringify(VIDEO)}); if (v.paused) v.play().catch(() => 0); return 1; })()`,
      userGesture: true });
    await b.waitFor((sel) => { const v = document.querySelector(sel); return v && !v.paused && v.currentTime > 2; }, { what: 'the film playing', timeout: 30000 }, VIDEO);
    stage('playing');
    await b.evaluate((sel) => {
      const v = document.querySelector(sel);
      window.__d47seeks.length = 0;
      window.__d47log = { seeking: 0, times: [] };
      v.addEventListener('seeking', () => { window.__d47log.seeking += 1; });
      window.__d47tick = setInterval(() => window.__d47log.times.push(v.currentTime), 1000);
    }, VIDEO);
    // R2 stops at the TV's own wall (playable - 2 = 14.5), a little before the listing's end.
    const near = Math.min(LISTED, playable - 2) - 1;
    await b.waitFor((sel, at) => document.querySelector(sel).currentTime > at, { what: 'the listing’s end', timeout: 30000 }, VIDEO, near);
    if (lost) {
      // As on the web: put the playhead 30 ms past the listing's end (P5's 42.027 over 42.0) when Chrome did not.
      await b.waitFor((sel, end) => document.querySelector(sel).currentTime > end - 0.1, { what: 'the last frame', timeout: 10000 }, VIDEO, LISTED);
      await b.evaluate((sel, end) => { const v = document.querySelector(sel); if (v.currentTime <= end) v.currentTime = end + 0.03; }, VIDEO, LISTED);
    }
    stage('at the end');
    await b.evaluate(() => { window.__d47log.times.length = 0; });
    await wait(20000);
    const sat = await b.evaluate((sel) => {
      const v = document.querySelector(sel), note = document.querySelector('.player-note'), spin = document.querySelector('.player .spinner');
      const shown = (el) => !!el && !el.classList.contains('hidden');
      const buf = []; for (let i = 0; i < v.buffered.length; i++) buf.push([+v.buffered.start(i).toFixed(3), +v.buffered.end(i).toFixed(3)]);
      return { ...window.__d47log, seeks: window.__d47seeks.slice(), time: v.currentTime, paused: v.paused, note: shown(note) ? note.textContent.trim() : '',
        spinner: shown(spin), buf, ready: v.readyState };
    }, VIDEO);
    state.playable = DURATION;
    state.listed = DURATION;
    state.ended = true;
    let after = null;
    try {
      await b.waitFor((sel, end) => document.querySelector(sel).currentTime > end + 4, { what: 'playing past the old end', timeout: 45000 }, VIDEO, LISTED);
    } catch (err) {
      after = String(err.message || err);
    }
    const end = await b.evaluate((sel) => { const v = document.querySelector(sel); return { time: v.currentTime, paused: v.paused }; }, VIDEO);
    return { sat, after, end, asks: server.asks.slice(), errors: await b.errors() };
  } finally {
    clearTimeout(guard);
    await b.close();
    film.drop();
  }
}

function check(got, label, seekings = 1) {
  const back = got.sat.seeks.filter((s) => s.to < s.from - 0.5);
  const moved = got.sat.times.slice(3, 13);
  const span = moved.length ? Math.max(...moved) - Math.min(...moved) : 0;
  let top = -Infinity, replayed = 0;
  got.sat.times.forEach((t, i) => {
    const prev = got.sat.times[i - 1];
    if (i && t > prev && t < top - 0.5) replayed += t - prev;
    top = Math.max(top, t);
  });
  const shows = got.sat.note ? 'words' : got.sat.spinner ? 'spinner' : 'none';
  console.log(`# ${label}: seeking x${got.sat.seeking}, back-seeks ${back.length} (${[...new Set(back.map((s) => s.by))].join(',') || 'none'}`
    + `${back.length ? ' ' + back.map((s) => `${s.from.toFixed(2)}->${s.to.toFixed(2)}`).slice(0, 3).join(' ') : ''}), `
    + `time ${got.sat.time.toFixed(2)} paused=${got.sat.paused}, picture span ${span.toFixed(2)} s over ${moved.length} s, replayed ${replayed.toFixed(2)} s, shows: ${shows}; `
    + `after growth ${got.after ? 'STUCK' : 'played on'} at ${got.end.time.toFixed(1)}, sessions ${got.asks.length}`);
  console.log(`# ${label}: readyState ${got.sat.ready}, buffered ${JSON.stringify(got.sat.buf)}`);
  assert.equal(back.length, 0, `the element went back ${back.length} times at the listing's end (by ${back.map((s) => `${s.by} ${s.from.toFixed(2)}→${s.to.toFixed(2)}`).join(', ')})`);
  assert.ok(got.sat.seeking <= seekings, `\`seeking\` ×${got.sat.seeking} while it sat at the listing's end`);
  assert.ok(replayed < 0.5, `no replay: ${replayed.toFixed(2)} s played again behind where it had been`);
  if (seekings === 1) assert.ok(span < 1, `the picture stays still: its time spanned ${span.toFixed(2)} s (a replay moves it)`);
  assert.notEqual(shows, 'none', 'the spinner or the waiting words show');
  assert.equal(got.after, null, `once the listing grows it plays on past ${LISTED} s by itself (at ${got.end.time.toFixed(1)} s, paused=${got.end.paused})`);
  assert.deepEqual(got.errors, []);
}

test('TV R1. the engine away (the download far ahead, the listing standing still): a still picture, no replay; plays on when the listing grows', { skip, timeout: 180000 }, async () => {
  check(await atListingEnd({ playable: DURATION - 10 }), 'TV R1 engine away');
});

test('TV R2. an ordinary slow download (the TV\'s wall just before the listing\'s end): a still picture with the words, no replay; plays on when it grows', { skip, timeout: 180000 }, async () => {
  check(await atListingEnd({ playable: LISTED + 0.5 }), 'TV R2 slow download');
});

test('TV R3. the download no longer known (the NAS answers as for a finished film while the listing stands still): a still picture, no replay; plays on when it grows', { skip, timeout: 180000 }, async () => {
  check(await atListingEnd({ playable: DURATION - 10, lost: true }), 'TV R3 download lost', 2);
});
