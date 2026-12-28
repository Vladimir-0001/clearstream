'use strict';
// Day 47 (docs/STREAMING.md "Day 47: engine restart mid-play"), in real Chrome (tests/sheet_browser.js) with the real
// hls.js 1.6 playing a real HLS film (ffmpeg's fMP4 segments). The P0 release proof, Dec 26: the download engine
// restarted under a playing copy, the MediaSource ended and hls.js raised "bufferAppendError … MediaSource readyState:
// ended" (not fatal). hls.js settles that itself BEFORE the page's listener (its ErrorController.onErrorOut, registered
// as hls.js is made): recoverMediaError detaches the element and attaches it again, then seeks back to the spot.
// Chrome's load algorithm leaves it PAUSED, with no "pause" event, so the page hears the error on an element that
// already reads paused at 0:00; it sat on a still picture until Play (2 of 3 runs, +206 s and +207 s).
// Here the page's own hls.js instance raises that same error (captured as the page creates it), so everything after
// it is the real hls.js and the real element: the re-attach, the pause, and what the page does about them.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d47_ended_browser.cjs. Skipped without Chrome or ffmpeg.
// Fail-before: CS_STATIC_DIR=<the base's app/static> runs the same test on another tree's page.
// B1  playing: after hls.js's re-attach the film plays on by itself, quietly, no new session (before: paused for good)
// B2  the viewer paused first: it stays paused, no new session, no words
// B3  a real end of the film (ffmpeg's ENDLIST, endOfStream): the element ends (`ended` fires), nothing loaded again, no words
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
// A copy still downloading, as in the proof.
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true,
  downloading: { fraction: 0.5, playable_seconds: DURATION }, audio: [{ codec: 'aac', channels: 1 }] };

// The page's hls.js instance, kept as the page makes it (the vendor script sets window.Hls).
const CAPTURE = `(() => {
  let H;
  Object.defineProperty(window, 'Hls', { configurable: true, get: () => H, set(v) {
    H = v;
    const attach = v && v.prototype && v.prototype.attachMedia;
    if (attach && !attach.d47) { v.prototype.attachMedia = function (m) { window.__d47hls = this; return attach.call(this, m); }; v.prototype.attachMedia.d47 = true; }
  } });
})();`;

function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d47-'));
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

function nas(files) {
  const asks = [];
  const bytes = (file, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw: fs.readFileSync(file), type });
  const answers = new Proxy({
    '/api/media/1': MEDIA, '/api/media/1/playback-info': INFO,
    '/api/playback/1': (req) => (req.method === 'PUT' ? reply(204) : { position: 0, duration: DURATION, updated_at: 1, server_time: Date.now() / 1000 }),
    '/api/media/1/hls': (req) => {
      const start = Math.floor(Number(new URLSearchParams(req.query).get('start')) || 0);
      asks.push(start);
      files.cut(start);
      return { session: `s${start}`, playlist: `/api/media/hls/s${start}/index.m3u8`, start, timeline: 'vod' };
    },
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      const m = /^\/api\/media\/hls\/s(\d+)(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[2]) return reply(204);
      if (m[2] === 'stats') return {};
      const file = path.join(files.cut(Number(m[1])), m[2]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return bytes(file, m[2].endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : m[2].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, asks };
}

const VIDEO = '#player-dialog video';
// What hls.js's buffer controller raises when an append meets an ended MediaSource, from the page's own instance.
const RAISE = `(() => {
  const h = window.__d47hls, H = window.Hls, v = document.querySelector(${JSON.stringify(VIDEO)});
  h.trigger(H.Events.ERROR, { type: H.ErrorTypes.MEDIA_ERROR, details: H.ErrorDetails.BUFFER_APPEND_ERROR, fatal: false,
    sourceBufferName: 'video', error: new Error('video SourceBuffer error. MediaSource readyState: ended'),
    frag: { start: Math.floor(v.currentTime) + 4, duration: 4 } });
  return true;
})()`;

async function realEnd() {
  const files = fixture();
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.open('#/watch/1');
    await b.waitFor((sel) => document.querySelector(sel), { what: 'the player' }, VIDEO);
    await b.send('Runtime.evaluate', { expression: `document.querySelector(${JSON.stringify(VIDEO)}).play()`, userGesture: true, awaitPromise: true });
    await b.waitFor((sel) => { const v = document.querySelector(sel); return v && !v.paused && v.currentTime > 2; }, { what: 'the film playing', timeout: 30000 }, VIDEO);
    await b.evaluate((sel, at) => { const v = document.querySelector(sel); window.__d47ended = false; v.addEventListener('ended', () => { window.__d47ended = true; }, { once: true }); v.currentTime = at; }, VIDEO, DURATION - 5);
    await b.waitFor(() => window.__d47ended, { what: 'the film ending', timeout: 30000 });
    const asked = server.asks.length;
    await wait(3000);
    const got = await b.evaluate((sel) => {
      const v = document.querySelector(sel), note = document.querySelector('#player-dialog .player-note, #player-dialog .player-error');
      return { ended: v.ended, time: v.currentTime, note: note ? note.textContent.trim() : '' };
    }, VIDEO);
    return { ...got, after: server.asks.slice(asked), errors: await b.errors() };
  } finally {
    await b.close();
    files.drop();
  }
}

async function endedUnder({ pauseFirst }) {
  const files = fixture();
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: CAPTURE });
    await b.open('#/watch/1');
    await b.waitFor((sel) => document.querySelector(sel), { what: 'the player' }, VIDEO);
    await b.send('Runtime.evaluate', { expression: `document.querySelector(${JSON.stringify(VIDEO)}).play()`, userGesture: true, awaitPromise: true });
    await b.waitFor((sel) => { const v = document.querySelector(sel); return v && !v.paused && v.currentTime > 6 && !!window.__d47hls; },
      { what: 'the film playing past 0:06', timeout: 30000 }, VIDEO);
    if (pauseFirst) {
      await b.send('Runtime.evaluate', { expression: `document.querySelector(${JSON.stringify(VIDEO)}).pause()`, userGesture: true });
      await wait(1000);
    }
    const asked = server.asks.length;
    const spot = await b.evaluate((sel) => document.querySelector(sel).currentTime, VIDEO);
    const emptied = b.evaluate((sel) => new Promise((resolve) => { document.querySelector(sel).addEventListener('emptied', () => resolve(true), { once: true }); setTimeout(() => resolve(false), 5000); }), VIDEO);
    await b.evaluate(RAISE);
    const reattached = await emptied;
    await wait(6000);
    const got = await b.evaluate((sel) => {
      const v = document.querySelector(sel), note = document.querySelector('#player-dialog .player-note, #player-dialog .player-error');
      return { paused: v.paused, time: v.currentTime, note: note ? note.textContent.trim() : '' };
    }, VIDEO);
    return { ...got, spot, reattached, asks: server.asks.slice(asked), errors: await b.errors() };
  } finally {
    await b.close();
    files.drop();
  }
}

test('B1. the MediaSource ended under a playing film: after hls.js re-attaches the element, it plays on by itself (before: paused for good)', { skip, timeout: 120000 }, async () => {
  const got = await endedUnder({ pauseFirst: false });
  assert.ok(got.reattached, 'hls.js re-attached the element (its recoverMediaError)');
  assert.equal(got.paused, false, `playing again 6 s later (at ${got.time.toFixed(1)} s, the error came at ${got.spot.toFixed(1)} s)`);
  assert.ok(got.time > got.spot + 2, `the picture moves on: ${got.spot.toFixed(1)} s → ${got.time.toFixed(1)} s`);
  assert.deepEqual(got.asks, [], 'no new session: the element still holds the buffer');
  assert.doesNotMatch(got.note, /damaged|Loading this part again/i, `no words: ${got.note}`);
  assert.deepEqual(got.errors, []);
});

test('B2. the viewer paused first: after the same error and re-attach it stays paused, no new session, no words', { skip, timeout: 120000 }, async () => {
  const got = await endedUnder({ pauseFirst: true });
  assert.ok(got.reattached, 'hls.js re-attached the element');
  assert.equal(got.paused, true, 'still paused');
  assert.deepEqual(got.asks, [], 'no new session');
  assert.doesNotMatch(got.note, /damaged|Loading this part again/i, `no words: ${got.note}`);
  assert.deepEqual(got.errors, []);
});

test('B3. a real end of the film still ends: `ended` fires, nothing loaded again after it, no words', { skip, timeout: 120000 }, async () => {
  const got = await realEnd();
  assert.ok(got.time > DURATION - 2, `at the end: ${got.time.toFixed(1)} s of ${DURATION}`);
  assert.deepEqual(got.after, [], 'no new session after the end');
  assert.doesNotMatch(got.note, /damaged|Loading this part again|Reconnecting/i, `no words: ${got.note}`);
  assert.deepEqual(got.errors, []);
});
