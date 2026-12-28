'use strict';
// Day 47 follow-up (docs/STREAMING.md "Day 47: the 2 s replay at the listing's end"), in real Chrome
// (tests/sheet_browser.js) with the real hls.js 1.6 playing a real HLS film (ffmpeg's fMP4 segments, 2 s each, as the
// NAS makes them) from a live EVENT playlist that stops growing: no #EXT-X-ENDLIST, the listing stands still at LISTED s.
// The live-cut proof (run 114723, P5): the element reached the listing's end, 0:42.03, and went back to 0:40.00 and
// played the same 2 s again, every ~3 s, 33 times. Wanted: a still picture with the waiting words, no replay.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d47_edge_replay_browser.cjs. Skipped without Chrome or ffmpeg.
// Fail-before: CS_STATIC_DIR=<the base's app/static> runs the same test on another tree's page.
// R1  the engine away: the download is far ahead, the listing stands still (P5)
// R2  an ordinary slow download: the viewer caught up with what is downloaded, and the listing ends there too
// R3  the download no longer known: after the first answer the NAS answers as for a finished film (P5's engine stop)
// Each: at the listing's end the element never seeks back (hls.js 1.6.13's live-edge resync did: base R3 16.03 -> 14),
// the picture stays still (no replay) and words show; once the listing grows it plays on past the old end by itself.
// R3's words are the 15 s look's "stopped arriving"/"Reconnecting" and a new session at the same place (the NAS says the
// download is over, so it is no edge hold).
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
const DURATION = 60;
const LISTED = 16; // where the listing stands still, in film seconds (8 segments of 2 s)
const MEDIA = { id: 1, title: 'Fixture.Film.mkv', rel_path: 'Films/Fixture.Film.mkv', kind: 'video', size: 2e6, mime: 'video/x-matroska', mtime: 1 };
const VIDEO = '#player-dialog video';

// Every write of the element's currentTime after the first frame, with who wrote it: hls.js's script or the page's.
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

function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d47r-'));
  const film = path.join(dir, 'film.mp4');
  const ff = (args) => execFileSync('ffmpeg', ['-v', 'error', '-y', ...args], { stdio: 'pipe' });
  // 44.1 kHz AAC: a segment's last audio frame (1024 samples, 23 ms) ends past its 2 s, so Chrome plays a few ms past the
  // listing's end, as P5 did (42.027 over a listing to 42.0). At 48 kHz 2 s is whole frames: no overshoot, no resync.
  ff(['-f', 'lavfi', '-i', `testsrc=size=160x90:rate=15:duration=${DURATION}`, '-f', 'lavfi', '-i', `sine=frequency=440:sample_rate=44100:duration=${DURATION}`,
    '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p', '-g', '30', '-keyint_min', '30', '-sc_threshold', '0', '-b:v', '60k',
    '-c:a', 'aac', '-b:a', '24k', '-shortest', film]);
  const out = path.join(dir, 's0');
  fs.mkdirSync(out);
  ff(['-i', film, '-c', 'copy', '-f', 'hls', '-hls_time', '2', '-hls_playlist_type', 'vod', '-hls_segment_type', 'fmp4',
    '-hls_fmp4_init_filename', 'init.mp4', '-hls_segment_filename', path.join(out, 'seg%d.m4s'), path.join(out, 'index.m3u8')]);
  // The segments as ffmpeg listed them: [{ inf, uri, end }].
  const lines = fs.readFileSync(path.join(out, 'index.m3u8'), 'utf8').split('\n');
  const head = [], segs = [];
  let end = 0;
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].startsWith('#EXTINF:')) {
      end += parseFloat(lines[i].slice(8));
      segs.push({ inf: lines[i], uri: lines[++i], end });
    } else if (!segs.length && lines[i] && !/^#EXT-X-(PLAYLIST-TYPE|ENDLIST)/.test(lines[i])) head.push(lines[i]);
  }
  // A live EVENT playlist, as the NAS's ffmpeg writes it while it converts (no #EXT-X-ENDLIST until it ends).
  const playlist = (upTo, ended) => [...head, '#EXT-X-PLAYLIST-TYPE:EVENT',
    ...segs.filter((s) => s.end <= upTo + 0.01).flatMap((s) => [s.inf, s.uri]), ...(ended ? ['#EXT-X-ENDLIST'] : []), ''].join('\n');
  return { dir: out, playlist, drop: () => fs.rmSync(dir, { recursive: true, force: true }) };
}

function nas(files, state) {
  const asks = [];
  const bytes = (raw, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw, type });
  const answers = new Proxy({
    '/api/media/1': MEDIA,
    // R3: after the first answer the NAS no longer knows the download (P5: the engine stopped) and answers as for a
    // finished film: no `downloading`, no `download_unknown`.
    '/api/media/1/playback-info': () => ({ mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true,
      ...(state.lost && state.infoAsks++ ? {} : { downloading: { fraction: state.playable / DURATION, playable_seconds: state.playable } }),
      audio: [{ codec: 'aac', channels: 1 }] }),
    '/api/playback/1': (req) => (req.method === 'PUT' ? reply(204) : { position: 0, duration: DURATION, updated_at: 1, server_time: Date.now() / 1000 }),
    '/api/media/1/hls': (req) => {
      asks.push(Math.floor(Number(new URLSearchParams(req.query).get('start')) || 0));
      return { session: 's0', playlist: '/api/media/hls/s0/index.m3u8', start: 0, timeline: 'event' };
    },
  }, {
    get(target, route) {
      if (typeof route !== 'string' || route in target) return target[route];
      const m = /^\/api\/media\/hls\/s0(?:\/(.+))?$/.exec(route);
      if (!m) return undefined;
      if (!m[1]) return reply(204);
      if (m[1] === 'stats') return {};
      if (m[1] === 'index.m3u8') return bytes(Buffer.from(files.playlist(state.listed, state.ended)), 'application/vnd.apple.mpegurl');
      const file = path.join(files.dir, m[1]);
      if (!fs.existsSync(file)) return reply(404, { detail: 'no' });
      return bytes(fs.readFileSync(file), m[1].endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
    },
  });
  return { answers, asks };
}

async function atListingEnd({ playable, lost = false }) {
  const files = fixture();
  const state = { listed: LISTED, ended: false, playable, lost, infoAsks: 0 };
  const server = nas(files, state);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: CAPTURE });
    await b.open('#/watch/1');
    await b.waitFor((sel) => document.querySelector(sel), { what: 'the player' }, VIDEO);
    await b.send('Runtime.evaluate', { expression: `document.querySelector(${JSON.stringify(VIDEO)}).play()`, userGesture: true, awaitPromise: true });
    await b.waitFor((sel) => { const v = document.querySelector(sel); return v && !v.paused && v.currentTime > 2; }, { what: 'the film playing', timeout: 30000 }, VIDEO);
    // From here on: every seek, every `seeking`, and the picture's time each second, while it sits at the listing's end.
    await b.evaluate((sel) => {
      const v = document.querySelector(sel);
      window.__d47seeks.length = 0;
      window.__d47log = { seeking: 0, times: [] };
      v.addEventListener('seeking', () => { window.__d47log.seeking += 1; });
      window.__d47tick = setInterval(() => window.__d47log.times.push(v.currentTime), 1000);
    }, VIDEO);
    await b.waitFor((sel, end) => document.querySelector(sel).currentTime > end - 1, { what: 'the listing’s end', timeout: 30000 }, VIDEO, LISTED);
    if (lost) {
      // P5's Chrome stood 27 ms past the listing's end (42.027 over 42.0), by the last audio frame. Chrome does that by
      // itself only in some runs (base R3 once stood at 16.04, once at 15.97), so put the playhead there when it did not.
      await b.waitFor((sel, end) => document.querySelector(sel).currentTime > end - 0.1, { what: 'the last frame', timeout: 10000 }, VIDEO, LISTED);
      await b.evaluate((sel, end) => { const v = document.querySelector(sel); if (v.currentTime <= end) v.currentTime = end + 0.03; }, VIDEO, LISTED);
    }
    await b.evaluate(() => { window.__d47log.times.length = 0; }); // the picture's time from the listing's end on
    await wait(20000);
    const sat = await b.evaluate((sel) => {
      const v = document.querySelector(sel), note = document.querySelector('#player-note');
      const buf = []; for (let i = 0; i < v.buffered.length; i++) buf.push([+v.buffered.start(i).toFixed(3), +v.buffered.end(i).toFixed(3)]);
      return { ...window.__d47log, seeks: window.__d47seeks.slice(), time: v.currentTime, paused: v.paused, note: note ? note.textContent.trim() : '', buf, ready: v.readyState, dur: v.duration };
    }, VIDEO);
    // The download and the listing go on.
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
    await b.close();
    files.drop();
  }
}

function check(got, label, words = /download|Waiting/i, seekings = 1) {
  const back = got.sat.seeks.filter((s) => s.to < s.from - 0.5);
  // 10 s from the listing's end, before the app's 15 s look (R3: a new session) starts the picture again.
  const moved = got.sat.times.slice(3, 13);
  const span = moved.length ? Math.max(...moved) - Math.min(...moved) : 0;
  // Seconds of picture played a second time: forward steps while behind the furthest point it had reached. A new
  // session that reads 0 while it loads and then resumes where it stood replays nothing.
  let top = -Infinity, replayed = 0;
  got.sat.times.forEach((t, i) => {
    const prev = got.sat.times[i - 1];
    if (i && t > prev && t < top - 0.5) replayed += t - prev;
    top = Math.max(top, t);
  });
  // What the run saw, for the write-up (numbers and who seeks only).
  console.log(`# ${label}: seeking x${got.sat.seeking}, back-seeks ${back.length} (${[...new Set(back.map((s) => s.by))].join(',') || 'none'}), `
    + `time ${got.sat.time.toFixed(2)} paused=${got.sat.paused}, picture span ${span.toFixed(2)} s over ${moved.length} s, replayed ${replayed.toFixed(2)} s, words: ${got.sat.note ? 'yes' : 'none'}; `
    + `after growth ${got.after ? 'STUCK' : 'played on'} at ${got.end.time.toFixed(1)}, sessions ${got.asks.length}`);
  console.log(`# ${label}: readyState ${got.sat.ready}, buffered ${JSON.stringify(got.sat.buf)}`);
  assert.equal(back.length, 0, `the element went back ${back.length} times at the listing's end (by ${back.map((s) => `${s.by} ${s.from.toFixed(2)}→${s.to.toFixed(2)}`).join(', ')})`);
  assert.ok(got.sat.seeking <= seekings, `\`seeking\` ×${got.sat.seeking} while it sat at the listing's end`);
  assert.ok(replayed < 0.5, `no replay: ${replayed.toFixed(2)} s played again behind where it had been`);
  if (seekings === 1) assert.ok(span < 1, `the picture stays still: its time spanned ${span.toFixed(2)} s (a replay moves it)`);
  assert.match(got.sat.note, words, `the waiting words show: "${got.sat.note}"`);
  assert.equal(got.after, null, `once the listing grows it plays on past ${LISTED} s by itself (at ${got.end.time.toFixed(1)} s, paused=${got.end.paused})`);
  assert.deepEqual(got.errors, []);
}

test('R1. the engine away (the download far ahead, the listing standing still): a still picture with the waiting words, no replay; plays on when the listing grows', { skip, timeout: 180000 }, async () => {
  check(await atListingEnd({ playable: DURATION - 10 }), 'R1 engine away');
});

test('R2. an ordinary slow download (the viewer caught up with what is downloaded): a still picture with the waiting words, no replay; plays on when it grows', { skip, timeout: 180000 }, async () => {
  check(await atListingEnd({ playable: LISTED + 0.5 }), 'R2 slow download');
});

test('R3. the download no longer known (the NAS answers as for a finished film while the listing stands still): a still picture with words, no replay; plays on when it grows', { skip, timeout: 180000 }, async () => {
  check(await atListingEnd({ playable: DURATION - 10, lost: true }), 'R3 download lost', /download|Waiting|stopped arriving|Trying again|Reconnecting/i, 2);
  // R3's 2 `seeking`: the test's own step past the end, and the app's new session resuming at the same place.
});
