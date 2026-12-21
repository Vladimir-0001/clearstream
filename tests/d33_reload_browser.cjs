'use strict';
// Day 33 P0 (docs/STREAMING.md "Day 33: a reload keeps the place"), in real Chrome (tests/sheet_browser.js) with a real
// HLS film (ffmpeg's fMP4 segments, played by hls.js): a reload while the film plays must leave the spot the viewer
// was at as the watch point. Chrome fires `pagehide`, the page ends its session (the element detaches, its time falls
// to 0) and then fires `visibilitychange` hidden: that second save wrote the session's start (here 0:40) as the newest
// point, and the page the reload opened went back there.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d33_reload_browser.cjs. Skipped without Chrome or ffmpeg.
// R1  playing 8 s into a session that began at 0:40, the page is reloaded: nothing at or before the session's start is
//     saved after the reload began, and the reopened player asks for a session from where the viewer was
// R2  the same for a film played from the beginning (past the 10 s a resume needs): the reload never saves 0:00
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
const MEDIA = { id: 1, title: 'Fixture.Film.mkv', rel_path: 'Films/Fixture.Film.mkv', kind: 'video', size: 2e6, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true, downloading: null,
  audio: [{ codec: 'aac', channels: 1 }] };

// The film (a test pattern, a key frame every second, a tone) and, per session start, the part of it from there as an
// fMP4 HLS stream: what the NAS's remux session cuts.
function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d33-'));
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
  return { dir, cut, drop: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

// The NAS as far as this page asks: the watch point (kept as PUT sends it), the session ask, the session's files.
function nas({ saved, files, pending = false, exits = 0 }) {
  const event = pending || exits > 0;
  const point = { position: saved, duration: DURATION, updated_at: 1 };
  const puts = [], asks = [];
  const bytes = (file, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw: fs.readFileSync(file), type });
  const answers = new Proxy({
    '/api/media/1': MEDIA, '/api/media/1/playback-info': exits ? { ...INFO, downloading: { playable_seconds: 30 } } : INFO,
    '/api/playback/1': (req) => {
      if (req.method === 'PUT') { puts.push({ at: Date.now(), position: req.body.position }); Object.assign(point, { position: req.body.position, updated_at: req.body.observed_at }); return reply(204); }
      return { ...point, server_time: Date.now() / 1000 };
    },
    '/api/media/1/hls': (req) => {
      const start = Math.floor(Number(new URLSearchParams(req.query).get('start')) || 0);
      asks.push({ at: Date.now(), start });
      files.cut(start);
      return { session: `s${start}`, playlist: `/api/media/hls/s${start}/index.m3u8`, start, timeline: event ? 'event' : 'vod' };
    },
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      const m = /^\/api\/media\/hls\/s(\d+)(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[2]) return reply(204); // the session's DELETE
      if (m[2] === 'stats') return {};
      if (exits && m[2] === 'index.m3u8') {
        exits--;
        return reply(404, { detail: 'Playback session has ended' }, [{ name: 'X-Clearstream-Ended', value: 'encoder' }]);
      }
      if (pending && m[2] === 'index.m3u8') {
        pending = false;
        return reply(503, { reason: 'playlist_pending', detail: 'Playback is still buffering' });
      }
      const file = path.join(files.cut(Number(m[1])), m[2]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return bytes(file, m[2].endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : m[2].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, puts, asks, point };
}

async function reloadWhilePlaying({ saved, playTo = 8 }) {
  const files = fixture();
  const server = nas({ saved, files });
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.open('#/watch/1');
    await b.waitFor(() => document.querySelector('#player-dialog video'), { what: 'the player' });
    // A real gesture, as a viewer's press on Play.
    await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true, awaitPromise: true });
    await b.waitFor((limit) => { const v = document.querySelector('#player-dialog video'); return v && !v.paused && v.currentTime > limit; },
      { what: 'the film playing past the point', timeout: 30000 }, playTo);
    const spot = await b.evaluate(() => document.querySelector('#player-dialog video').currentTime);
    const startedAt = server.asks[0].start;
    const mark = server.puts.length, asked = server.asks.length;
    const loaded = new Promise((resolve) => setTimeout(resolve, 0));
    await loaded;
    await b.send('Page.reload');
    await b.waitFor(() => document.querySelector('#player-dialog video') && document.readyState === 'complete', { what: 'the page again' });
    await wait(1500); // the new page's own saves, if any
    return { startedAt, spot: startedAt + spot, puts: server.puts.slice(mark), asks: server.asks.slice(asked), errors: await b.errors() };
  } finally {
    await b.close();
    files.drop();
  }
}

test('R1. a reload 8 s into a session that began at 0:40 saves nothing at or before the start and reopens at the spot', { skip, timeout: 120000 }, async () => {
  const got = await reloadWhilePlaying({ saved: 40 });
  assert.equal(got.startedAt, 40, 'the session began at the saved point');
  assert.ok(got.spot > 47, `playing past 0:47 (${got.spot.toFixed(1)})`);
  for (const put of got.puts) assert.ok(put.position >= got.spot - 2, `a save at ${put.position.toFixed(1)} s after the reload began: the viewer was at ${got.spot.toFixed(1)} s (the session started at 40)`);
  assert.ok(got.asks.length >= 1, 'the reopened player asks for a session');
  assert.ok(got.asks[0].start >= Math.floor(got.spot) - 2, `its session starts at ${got.asks[0].start} s: the viewer was at ${got.spot.toFixed(1)} s`);
});

test('R2. a film played from the beginning is never saved as 0:00 by a reload', { skip, timeout: 120000 }, async () => {
  const got = await reloadWhilePlaying({ saved: 0, playTo: 14 });
  assert.equal(got.startedAt, 0);
  assert.ok(got.spot > 13, `playing past 0:13 (${got.spot.toFixed(1)})`);
  for (const put of got.puts) assert.ok(put.position >= got.spot - 2, `a save at ${put.position.toFixed(1)} s after the reload began: the viewer was at ${got.spot.toFixed(1)} s`);
  // The next page takes the newest of its two points: the leave's checkpoint, unless it fell back to the start.
  assert.ok(got.asks.length >= 1 && got.asks[0].start >= Math.floor(got.spot) - 2, `the reopened player's session starts at ${got.asks[0]?.start} s: the viewer was at ${got.spot.toFixed(1)} s`);
});

test('a pending event playlist plays on the original session with no page errors', { skip, timeout: 60000 }, async () => {
  const files = fixture();
  const server = nas({ saved: 0, files, pending: true });
  const b = await launch({ answers: server.answers });
  try {
    await b.open('#/watch/1');
    await b.waitFor(() => document.querySelector('#player-dialog video'), { what: 'video element' });
    await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true });
    await b.waitFor(() => document.querySelector('#player-dialog video')?.currentTime > 0.3, { what: 'playing after 503' });
    assert.equal(server.asks.length, 1, 'reuse the running encoder');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});

test('repeated encoder exits show Try again and a click plays the download', { skip, timeout: 60000 }, async () => {
  const files = fixture();
  const server = nas({ saved: 0, files, exits: 3 });
  const b = await launch({ answers: server.answers });
  try {
    await b.open('#/watch/1');
    await b.waitFor(() => !!document.querySelector('.player-error') ||
      performance.getEntriesByType('resource').filter(r => r.name.endsWith('/index.m3u8')).length >= 4,
      { what: 'retry card or uncapped fourth start' });
    assert.equal(server.asks.length, 3);
    assert.equal(await b.evaluate(() => document.activeElement.textContent.trim()), 'Try again');
    await b.send('Runtime.evaluate', { expression: 'document.activeElement.click()', userGesture: true });
    await b.waitFor(() => document.querySelector('#player-dialog video')?.currentTime > 0.3, { what: 'picture after retry' });
    assert.equal(server.asks.length, 4);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});
