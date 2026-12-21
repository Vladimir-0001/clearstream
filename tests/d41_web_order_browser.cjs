'use strict';
// Day 41 round 2 (review of #625; docs/STREAMING.md "Day 41: round 2"), in real Chrome (tests/sheet_browser.js) with a
// real HLS film (ffmpeg's fMP4 segments, played by hls.js). The player's close asks Home's Continue row and the open
// title sheet before its PUT lands, and again after. When the first answer came last, it drew the older point over the
// newer one: Home went from 26.7% back to 11.1%, the sheet from 0:24 back to 0:10. A read asked while the close's save
// is still on its way is held here until the read asked after it has been answered and drawn.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_web_order_browser.cjs. Skipped without Chrome or ffmpeg.
// W1  Home's Continue row keeps the point the close saved.
// W2  The open title sheet keeps it: "Stopped at" never draws the older point, not even for a moment.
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
const JUMP = 60; // where the film is moved to just before Back: far from any save the NAS already had
const ID = 'tt7000042';
const MEDIA = { id: 1, title: 'Fixture.Film.mkv', rel_path: 'Films/Fixture.Film.mkv', kind: 'video', size: 2e6, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: DURATION, video: { codec: 'h264' }, convertible: true, downloading: null,
  audio: [{ codec: 'aac', channels: 1 }] };
const TITLE = { id: ID, kind: 'movie', title: 'Fixture Film', year: '2020', description: 'A test pattern.', poster: null, backdrop: null,
  rating: '', runtime: '2 min', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false, trailer: null, episodes: [],
  disambiguator: null };

// The film (a test pattern, a key frame every second, a tone), cut from a session's start as the NAS's remux does.
function fixture() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir().length > 60 ? '/tmp' : os.tmpdir(), 'cs-d41o-'));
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

// The NAS: one film under way at 0:10. Saves are answered at once while it plays. From `hold()` on, every PUT waits
// for `release()`, and a read asked while a PUT waits is answered with what the NAS had when it was asked, but only at
// `late()`: the close's first reads come back last.
function nas(files) {
  const point = { position: SAVED, duration: DURATION, updated_at: Date.now() / 1000 - 3600 };
  const held = [], late = [], puts = [];
  let holding = false;
  const bytes = (file, type) => ({ [Object.getOwnPropertySymbols(reply(200))[0]]: true, status: 200, raw: fs.readFileSync(file), type });
  const row = () => ({ media: MEDIA, position: point.position, duration: DURATION, played_at: point.updated_at, updated_at: point.updated_at,
    display: { title: 'Fixture Film', kind: 'movie' } });
  const avail = () => ({ local: [{ media: MEDIA, season: null, episodes: [], position: point.position, duration: DURATION,
    played_at: point.updated_at, added_by: null }], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0,
    version: `v${point.updated_at}` });
  // A read: answered now, unless the close's save is still on its way (then later, with what the NAS has now).
  const read = (body) => () => {
    const now = body();
    if (!held.length) return now;
    return new Promise((resolve) => late.push(() => resolve(now)));
  };
  const answers = new Proxy({
    '/api/playback': read(() => [row()]),
    '/api/playback/next-up': [],
    '/api/media/1': MEDIA, '/api/media/1/playback-info': INFO,
    [`/api/entertainment/title/movie/${ID}`]: TITLE,
    [`/api/entertainment/availability/movie/${ID}`]: read(avail),
    '/api/playback/1': (req) => {
      if (req.method !== 'PUT') return { ...point, server_time: Date.now() / 1000 };
      puts.push(req.body.position);
      const take = () => {
        if (req.body.observed_at >= point.updated_at) Object.assign(point, { position: req.body.position, updated_at: req.body.observed_at });
        return reply(204);
      };
      if (!holding) return take();
      return new Promise((resolve) => held.push(() => resolve(take())));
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
  return {
    answers, puts, point,
    hold: () => { holding = true; },
    lateCount: () => late.length,
    release: () => held.splice(0).forEach((go) => go()),
    late: () => late.splice(0).forEach((go) => go()),
  };
}

// Plays the open player's film past 14 s (the NAS hears a save or two), then moves it to JUMP and closes it while the
// NAS holds every save: the close's reads go out before its PUT has landed.
async function watchThenBack(b, server) {
  await b.waitFor(() => document.querySelector('#player-dialog[open] video'), { what: 'the player' });
  await b.send('Runtime.evaluate', { expression: 'document.querySelector("#player-dialog video").play()', userGesture: true, awaitPromise: true });
  await b.waitFor(() => { const v = document.querySelector('#player-dialog video'); return v && !v.paused && v.currentTime > 14; },
    { what: 'the film playing 14 s on', timeout: 30000 });
  assert.ok(server.puts.length >= 1, 'the NAS heard a save while it played (so Home forgot its cached reads)');
  server.hold();
  await b.evaluate((at) => { document.querySelector('#player-dialog video').currentTime = at; return true; }, JUMP);
  await b.waitFor((at) => { const v = document.querySelector('#player-dialog video'); return v && v.currentTime >= at - 1 && v.readyState >= 2; },
    { what: `the film at ${JUMP} s`, timeout: 30000 }, JUMP);
  await b.key('Escape');
  await b.waitFor(() => !document.querySelector('#player-dialog').open, { what: 'the player closed' });
  await wait(500);
  assert.ok(server.lateCount() >= 1, 'a read went out while the close\'s save was on its way (else this test checks nothing)');
  const before = server.point.position;
  server.release();
  await wait(300);
  server.release(); // a save the first answer let through
  assert.ok(server.point.position >= JUMP - 1, `the NAS has the point the close saved: ${server.point.position} (before: ${before})`);
  return before;
}

// Home's Continue watching: how far along its bar shows the film.
const shown = () => {
  const bars = [...document.querySelectorAll('#continue-shelf [style*="width"]')].map((e) => parseFloat(e.style.width)).filter(Number.isFinite);
  return bars.length ? Math.max(...bars) : null;
};
async function settle(b, fn, ok, ms = 3000) {
  let now = null;
  for (const until = Date.now() + ms; Date.now() < until; await wait(100)) if (ok((now = await b.evaluate(fn)))) break;
  return now;
}

test('W1: Home\'s Continue row keeps the point the close saved when an older read lands last', { skip, timeout: 120000 }, async () => {
  const files = fixture();
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000 });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .continuity-play'), { what: 'the Resume surface' });
    await b.click('#continue-shelf .continuity-play');
    const old = await watchThenBack(b, server);
    const want = (100 * server.point.position) / DURATION;
    const fresh = await settle(b, shown, (v) => Math.abs(v - want) < 1);
    assert.ok(Math.abs(fresh - want) < 1, `Home shows the saved point once the NAS has it: ${fresh}% (want ${want.toFixed(1)}%)`);
    server.late(); // the reads asked before the save landed answer now, with the older point
    await wait(800);
    const after = await b.evaluate(shown);
    assert.ok(Math.abs(after - want) < 1,
      `Home still shows ${want.toFixed(1)}% after the older read landed: ${after}% (before: it went back to ${((100 * old) / DURATION).toFixed(1)}%)`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});

// The open sheet: its "Stopped at" line and its Resume button's time.
const sheetSays = () => {
  const d = document.querySelector('#title-dialog[open]');
  if (!d) return null;
  const m = /Stopped at (\d+:\d\d)/.exec(d.textContent);
  return m ? m[1] : null;
};
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

test('W2: the open title sheet keeps the point the close saved when an older read lands last', { skip, timeout: 120000 }, async () => {
  const files = fixture();
  const server = nas(files);
  const b = await launch({ answers: server.answers, timeout: 30000, storage: { 'clearstream.rights.sbx-member': '1' } });
  try {
    await b.open(`#/title/movie/${ID}`);
    await b.waitFor((c) => document.querySelector('#title-dialog[open]')?.textContent.includes(`Stopped at ${c}`),
      { what: 'the sheet at 0:10' }, clock(SAVED));
    await b.click('#title-dialog[open] .hero-actions .btn-primary');
    const old = await watchThenBack(b, server);
    const want = clock(server.point.position);
    const fresh = await settle(b, sheetSays, (v) => v === want);
    assert.equal(fresh, want, 'the sheet shows the saved point once the NAS has it');
    // Every point the sheet draws from here on (a stale draw can be put right a moment later by the sheet's own progress
    // read, so the end state alone misses it: the person still sees the older point jump in).
    await b.evaluate(() => {
      const seen = (window.__seen = []);
      const look = () => { const d = document.querySelector('#title-dialog[open]'); const m = d && /Stopped at (\d+:\d\d)/.exec(d.textContent); if (m) seen.push(m[1]); };
      new MutationObserver(look).observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true });
      return true;
    });
    server.late();
    await wait(800);
    const drawn = [...new Set(await b.evaluate(() => window.__seen))];
    assert.deepEqual(drawn.filter((c) => c !== want), [], `the sheet never went back from ${want} once the older read landed (drew ${drawn.join(', ')})`);
    assert.equal(await b.evaluate(sheetSays), want, `the sheet still says ${want} after the older read landed (before: back to ${clock(old)})`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
    files.drop();
  }
});
