'use strict';
// Riptide Neon v2 Slice 3: Event-HLS First-Picture Pipeline (docs/STREAMING.md).
//
// 1. Unit tests (player_harness.js):
//    - Owned-library & downloading hls.js Event-HLS starts send fast_start=1 and attach hls.js on segment 0
//      (no 4 s listFirst loop), while paused opens, mid-film refills, Apple native HLS, and Native VOD omit it.
//    - Early startup playlist refresh on LEVEL_LOADED reschedules levelController (~350 ms) while
//      details.live && details.fragments.length < 3, stops at >= 3 or VOD/ENDLIST, caps at 8, skips already-overdue
//      LEVEL_LOADED without burning retries or firing duplicate LEVEL_LOADING (P2 #5), ignores initial startPosition
//      "seeking" before p.positionReady (B2), and cancels cleanly on post-positionReady user seeking / DESTROYING / abort.
// 2. Real headless Chromium + vendored hls.light.min.js + real FFmpeg fMP4 playback:
//    - Normal Event-HLS transcode (1 s init segment + 2 s segments): fast first-frame, early reload before
//      seg 0 ends, 0 stalls and 0 buffer holes over 15 s.
//    - 10 s long-GOP copy fixture from t=0 (Kestrelyn regression): releases on seg 0, reloads in ~350 ms,
//      0 stalls and 0 holes across the t=10 s seam & 15 s playback.
//    - 10 s long-GOP copy resume with startPosition=4.0 (B2 regression): hls.js fires native <video> "seeking"
//      before positionReady; early startup refresh survives it, reloads in ~350 ms, and crosses the t=10 s seam
//      past t=16 s with 0 stalls and 0 buffer holes.
//
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d36_neon_v2_first_picture.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const { execFile, execFileSync } = require('node:child_process');
const harness = require('./player_harness.js');

const CHROME = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1248/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find((p) => p && fs.existsSync(p));
const HAVE_FFMPEG = (() => {
  try { execFileSync('ffmpeg', ['-version'], { stdio: 'ignore' }); return true; } catch { return false; }
})();
const APP_SRC = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const HLS_SRC = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'vendor', 'hls.light.min.js'), 'utf8');

const eventList = (durations) => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:EVENT',
  `#EXT-X-TARGETDURATION:${Math.ceil(Math.max(...durations))}`, '#EXT-X-MAP:URI="init.mp4"',
  ...durations.map((d, i) => `#EXTINF:${d.toFixed(6)},\nseg${String(i).padStart(5, '0')}.m4s`), ''].join('\n');

function assertAppStartupInvariants() {
  const manifestAt = APP_SRC.indexOf('client.on(window.Hls.Events.MANIFEST_LOADED');
  assert.ok(manifestAt >= 0, 'app.js has MANIFEST_LOADED handler');
  const startupAt = APP_SRC.indexOf('let startupReloads = 0');
  assert.ok(startupAt >= 0, 'app.js has startupReloads logic');
  const endMarker = 'else startupDone = true;';
  const endAt = APP_SRC.indexOf(endMarker, startupAt);
  assert.ok(endAt > startupAt, 'app.js has startupReloads cap');
  const slice = APP_SRC.slice(startupAt, endAt + endMarker.length + 30);
  assert.ok(slice.includes('details?.fragments?.length') && slice.includes('count >= 3'), 'stops once 3 segments listed');
  assert.ok(slice.includes('startupReloads < 8'), 'capped cleanly');
  assert.ok(slice.includes('if (p.positionReady) stopStartupReload()'), 'B2: seeking cancel gated on p.positionReady');
  assert.ok(slice.includes('DESTROYING'), 'cancelled on destroy');
  assert.ok(slice.indexOf('startupReloads++') > slice.indexOf('details.requestScheduled > due'),
    'P2 #5: overdue LEVEL_LOADED skips startupReloads++ and loadPlaylist()');
}

function attachLevelEvents(t) {
  Object.assign(t.ctx.window.Hls.Events, {
    MANIFEST_LOADED: 'hlsManifestLoaded',
    LEVEL_LOADED: 'hlsLevelLoaded',
    DESTROYING: 'hlsDestroying',
  });
}

// ---------- 1. Unit tests via player_harness.js

test('S3-U1. Event-HLS hls.js starts send fast_start=1 and attach on seg 0; paused, native HLS, and VOD omit fast_start', async () => {
  const t = harness.player({ position: 0, info: { mode: 'transcode', downloading: false } });
  attachLevelEvents(t);
  const calls = [];
  t.ctx.fetch = async (url) => {
    calls.push(url);
    return { ok: true, status: 200, headers: { get: () => null }, text: async () => eventList([1.0]) };
  };
  await t.open();
  await t.answer();
  assert.ok(/[?&]fast_start=1(&|$)/.test(t.requests[0].path), `owned Event-HLS opts into fast_start=1 (${t.requests[0].path})`);
  assert.equal(t.clients.length, 1, 'hls.js created immediately on 1 s segment 0');
  assert.equal(calls.filter((u) => /index\.m3u8/.test(u)).length, 1, 'only 1 playlist fetch before attach');

  // Downloading Event-HLS on hls.js also opts into fast_start=1.
  const dl = harness.player({ position: 0, info: { mode: 'remux', downloading: { playable_seconds: 30 } } });
  attachLevelEvents(dl);
  await dl.open();
  await dl.answer();
  assert.ok(/[?&]fast_start=1(&|$)/.test(dl.requests[0].path), `downloading Event-HLS opts into fast_start=1 (${dl.requests[0].path})`);

  // Paused open omits fast_start=1.
  const paused = harness.player({ position: 0, info: { mode: 'transcode', downloading: false } });
  await paused.open({ paused: true });
  await paused.answer();
  assert.ok(!/fast_start=/.test(paused.requests[0].path), `paused open omits fast_start (${paused.requests[0].path})`);

  // Apple native HLS (downloading and finished VOD) omits fast_start=1.
  const appleDl = harness.player({ apple: true, position: 0, info: { mode: 'remux', downloading: { playable_seconds: 30 } } });
  await appleDl.open();
  await appleDl.answer();
  assert.ok(!/fast_start=/.test(appleDl.requests[0].path), `Apple native HLS omits fast_start (${appleDl.requests[0].path})`);

  const appleVod = harness.player({ apple: true, position: 0, info: { mode: 'remux', downloading: false } });
  await appleVod.open();
  await appleVod.answer();
  assert.ok(!/fast_start=/.test(appleVod.requests[0].path), `Native VOD omits fast_start (${appleVod.requests[0].path})`);
});

test('S3-U2. LEVEL_LOADED reschedules early reload, ignores overdue reload (P2 #5), survives initial seeking before positionReady (B2), and cancels on user seek', async () => {
  assertAppStartupInvariants();
  const t = harness.player({ position: 84, info: { mode: 'remux', downloading: false } });
  attachLevelEvents(t);
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => eventList([10.0]) });
  await t.open();
  await t.answer();
  const c = t.client();
  let reloads = 0;
  c.levelController = { loadPlaylist() { reloads++; } };
  const now = () => (typeof t.ctx.performance === 'object' ? t.ctx.performance.now() : Date.now());

  // B2: hls.js fires native <video> "seeking" for initial startPosition BEFORE p.positionReady is true.
  // Early startup refresh MUST survive that initial seeking event!
  t.video().emit('seeking');
  const d1 = { live: true, fragments: [{ start: 0, duration: 10 }], requestScheduled: now() + 10000 };
  c.fire('hlsLevelLoaded', { details: d1 });
  assert.equal(reloads, 1, 'B2: early reload survives initial startPosition seeking before positionReady');
  assert.ok(d1.requestScheduled <= now() + 400, `rescheduled early (${d1.requestScheduled - now()} ms)`);

  // P2 #5: already-overdue LEVEL_LOADED (requestScheduled <= now + 350) must NOT fire duplicate loadPlaylist or burn a retry.
  const overdue = { live: true, fragments: [{ start: 0, duration: 10 }], requestScheduled: now() - 50 };
  c.fire('hlsLevelLoaded', { details: overdue });
  assert.equal(reloads, 1, 'P2 #5: overdue LEVEL_LOADED skips loadPlaylist() and does not burn retry');

  // Segment 0 + 1 (2 segments): still < 3, schedules one more early reload.
  const d2 = { live: true, fragments: [{ start: 0, duration: 10 }, { start: 10, duration: 10 }], requestScheduled: now() + 10000 };
  c.fire('hlsLevelLoaded', { details: d2 });
  assert.equal(reloads, 2);

  // 3 segments listed: startup phase ends, normal targetDuration cadence preserved.
  const d3 = { live: true, fragments: [{ start: 0, duration: 10 }, { start: 10, duration: 10 }, { start: 20, duration: 10 }], requestScheduled: now() + 10000 };
  c.fire('hlsLevelLoaded', { details: d3 });
  assert.equal(reloads, 2, 'stops early reloads once 3 segments are listed');

  // Cap test: a playlist stuck at 1 segment caps at 8 refreshes (overdue events do not count against the 8 cap).
  const u = harness.player({ position: 0, info: { mode: 'remux', downloading: false } });
  attachLevelEvents(u);
  u.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => eventList([2.0]) });
  await u.open();
  await u.answer();
  const uc = u.client();
  let uReloads = 0;
  uc.levelController = { loadPlaylist() { uReloads++; } };
  const uNow = () => (typeof u.ctx.performance === 'object' ? u.ctx.performance.now() : Date.now());
  uc.fire('hlsLevelLoaded', { details: { live: true, fragments: [{ start: 0, duration: 2 }], requestScheduled: uNow() + 50 } });
  assert.equal(uReloads, 0, 'already-soon reload skipped');
  for (let i = 0; i < 15; i++) {
    uc.fire('hlsLevelLoaded', { details: { live: true, fragments: [{ start: 0, duration: 2 }], requestScheduled: uNow() + 2000 } });
  }
  assert.equal(uReloads, 8, 'capped cleanly at 8 early startup reloads');

  // B2 user seek: once p.positionReady becomes true (playing), a real user "seeking" DOES cancel startup refresh.
  const w = harness.player({ position: 0, info: { mode: 'remux', downloading: false } });
  attachLevelEvents(w);
  w.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => eventList([2.0]) });
  await w.open();
  await w.answer();
  await w.plays(0.5);
  const wc = w.client();
  let wReloads = 0;
  wc.levelController = { loadPlaylist() { wReloads++; } };
  const wNow = () => (typeof w.ctx.performance === 'object' ? w.ctx.performance.now() : Date.now());
  w.video().emit('seeking');
  wc.fire('hlsLevelLoaded', { details: { live: true, fragments: [{ start: 0, duration: 2 }], requestScheduled: wNow() + 2000 } });
  assert.equal(wReloads, 0, 'user seek after positionReady cancels startup refresh');
});

// ---------- 2. Real headless Chromium + hls.js + real FFmpeg fMP4 playback (2 s, 10 s GOP, and B2 startPosition > 0)

// The HLS muxer's option for its segment muxer, asked of this FFmpeg as the app asks it (app/transcode.py
// segment_options_flag): -hls_segment_options where listed, else the 4.4 name -hls_ts_options (FFmpeg 6.1 rejects that
// one; the laptop's 2026-12-27 run of this file was red on it).
let segmentOptionsFlag = null;
function segmentOptions() {
  if (segmentOptionsFlag === null) {
    let help = '';
    try { help = execFileSync('ffmpeg', ['-hide_banner', '-h', 'muxer=hls'], { encoding: 'utf8', timeout: 10000 }); } catch { /* the 4.4 name */ }
    segmentOptionsFlag = /^\s*-hls_segment_options\b/m.test(help) ? '-hls_segment_options' : '-hls_ts_options';
  }
  return segmentOptionsFlag;
}

function generateHlsFixture(dir, { duration, gopSeconds, initTime = null }) {
  const fps = 24;
  const gopFrames = gopSeconds * fps;
  const kfExpr = initTime
    ? `expr:if(eq(n_forced,0),1,gte(t,${initTime}+(n_forced-1)*${gopSeconds}))`
    : `expr:gte(t,n_forced*${gopSeconds})`;
  const hlsExtra = initTime ? ['-hls_init_time', String(initTime)] : [];
  execFileSync('ffmpeg', [
    '-y', '-hide_banner', '-loglevel', 'error',
    '-f', 'lavfi', '-i', `testsrc2=size=320x180:rate=${fps}:duration=${duration}`,
    '-f', 'lavfi', '-i', `sine=frequency=440:sample_rate=48000:duration=${duration}`,
    '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency', '-pix_fmt', 'yuv420p',
    '-g', String(gopFrames), '-keyint_min', String(gopFrames), '-sc_threshold', '0',
    '-force_key_frames', kfExpr,
    '-c:a', 'aac', '-b:a', '96k', '-ac', '2', '-ar', '48000',
    segmentOptions(), 'movflags=+skip_sidx',
    '-f', 'hls', ...hlsExtra, '-hls_time', String(gopSeconds), '-hls_playlist_type', 'event',
    '-hls_segment_type', 'fmp4', '-hls_fmp4_init_filename', 'init.mp4',
    '-hls_flags', 'independent_segments',
    '-hls_segment_filename', path.join(dir, 'seg%05d.m4s'),
    path.join(dir, 'index.m3u8'),
  ], { timeout: 60000 });
  const raw = fs.readFileSync(path.join(dir, 'index.m3u8'), 'utf8');
  const lines = raw.split(/\r?\n/);
  const segs = [];
  for (let i = 0; i < lines.length; i++) {
    const m = /^#EXTINF:([0-9.]+),/.exec(lines[i]);
    if (m && lines[i + 1]) segs.push({ duration: Number(m[1]), file: lines[i + 1].trim() });
  }
  const tdMatch = /#EXT-X-TARGETDURATION:(\d+)/.exec(raw);
  return { segs, targetDuration: tdMatch ? Number(tdMatch[1]) : gopSeconds };
}

async function runChromePlayback({ duration, gopSeconds, initTime = null, revealScheduleMs, startPosition = 0, targetPlaySeconds = 15.0 }) {
  assertAppStartupInvariants();
  const tmpBase = os.tmpdir().length > 40 ? '/tmp' : os.tmpdir();
  const dir = fs.mkdtempSync(path.join(tmpBase, 'cs-s3-'));
  const hlsDir = path.join(dir, 'hls');
  fs.mkdirSync(hlsDir);
  const { segs, targetDuration } = generateHlsFixture(hlsDir, { duration, gopSeconds, initTime });

  const playlistReqs = [];
  let firstReqAt = 0;
  let report = null;
  let resolveDone;
  const donePromise = new Promise((r) => { resolveDone = r; });

  const server = http.createServer((req, res) => {
    if (req.url === '/hls.js') {
      res.setHeader('Content-Type', 'application/javascript');
      return res.end(HLS_SRC);
    }
    if (req.url.startsWith('/report')) {
      let body = '';
      req.on('data', (c) => { body += c; });
      req.on('end', () => {
        try { report = JSON.parse(body); } catch { report = { parseError: body }; }
        res.end('ok');
        resolveDone();
      });
      return;
    }
    if (req.url === '/live/index.m3u8') {
      const now = Date.now();
      if (!firstReqAt) firstReqAt = now;
      const elapsed = now - firstReqAt;
      playlistReqs.push(elapsed);
      let count = 1;
      for (let i = 1; i < segs.length; i++) {
        if (elapsed >= revealScheduleMs(i)) count = i + 1;
      }
      const listed = segs.slice(0, count);
      const out = ['#EXTM3U', '#EXT-X-VERSION:7', `#EXT-X-TARGETDURATION:${targetDuration}`,
        '#EXT-X-MEDIA-SEQUENCE:0', '#EXT-X-PLAYLIST-TYPE:EVENT', '#EXT-X-INDEPENDENT-SEGMENTS',
        '#EXT-X-MAP:URI="init.mp4"'];
      for (const s of listed) out.push(`#EXTINF:${s.duration.toFixed(6)},`, s.file);
      if (count === segs.length) out.push('#EXT-X-ENDLIST');
      res.setHeader('Content-Type', 'application/vnd.apple.mpegurl');
      return res.end(out.join('\n') + '\n');
    }
    if (req.url.startsWith('/live/')) {
      const name = path.basename(req.url.split('?')[0]);
      const file = path.join(hlsDir, name);
      if (!fs.existsSync(file)) { res.statusCode = 404; return res.end(); }
      res.setHeader('Content-Type', name.endsWith('.mp4') ? 'video/mp4' : 'video/iso.segment');
      return res.end(fs.readFileSync(file));
    }
    res.setHeader('Content-Type', 'text/html');
    res.end(`<!doctype html><html><body><video muted playsinline autoplay></video><script src="/hls.js"></script><script>
      const v = document.querySelector('video');
      const t0 = performance.now();
      let firstFrameMs = null, stalls = 0, holes = 0, fatalErrors = [], initialSeekingSeen = 0;
      let positionReady = false, startupReloads = 0, startupDone = false, reported = false;
      const finish = (extra = {}) => {
        if (reported) return;
        reported = true;
        const ranges = [];
        for (let i = 0; i < v.buffered.length; i++) ranges.push([+v.buffered.start(i).toFixed(3), +v.buffered.end(i).toFixed(3)]);
        fetch('/report', { method: 'POST', body: JSON.stringify({
          firstFrameMs, currentTime: +v.currentTime.toFixed(3), stalls, holes, fatalErrors, ranges, initialSeekingSeen, ...extra
        }) });
      };
      v.addEventListener('seeking', () => {
        if (!positionReady) { initialSeekingSeen++; return; }
        startupDone = true;
      });
      v.addEventListener('playing', () => {
        positionReady = true;
        if (firstFrameMs === null) firstFrameMs = Math.round(performance.now() - t0);
      });
      v.addEventListener('waiting', () => {
        if (firstFrameMs !== null && v.currentTime < ${targetPlaySeconds}) stalls++;
      });
      const client = new Hls({ enableWorker: false, lowLatencyMode: false, liveSyncDurationCount: 1, startPosition: ${startPosition}, startFragPrefetch: true, maxBufferLength: 30 });
      client.on(Hls.Events.MANIFEST_LOADED, (_e, { levels } = {}) => levels?.forEach((l) => {
        if (l.details?.live) l.details.requestScheduled = -1;
      }));
      client.on(Hls.Events.LEVEL_LOADED, (_e, { details } = {}) => {
        if (!startupDone) {
          const count = details?.fragments?.length || 0;
          if (!details?.live || count >= 3) startupDone = true;
          else if (startupReloads < 8) {
            const due = performance.now() + 350;
            if (!(details.requestScheduled > 0) || details.requestScheduled > due) {
              startupReloads++;
              details.requestScheduled = due;
              client.levelController?.loadPlaylist?.();
            }
          } else startupDone = true;
        }
      });
      client.on(Hls.Events.ERROR, (_e, data) => {
        if (data.details === 'bufferSeekOverHole' || data.details === 'bufferStalledError') holes++;
        if (data.fatal) { fatalErrors.push(data.details || data.type); finish({ aborted: true }); }
      });
      v.addEventListener('timeupdate', () => {
        if (v.currentTime >= ${targetPlaySeconds}) finish();
      });
      v.addEventListener('ended', () => finish({ ended: true }));
      client.loadSource('/live/index.m3u8');
      client.attachMedia(v);
      v.play().catch(() => {});
      setTimeout(() => finish({ timedOut: true }), 26000);
    </script></body></html>`);
  });

  await new Promise((r) => server.listen(0, '127.0.0.1', r));
  const chrome = execFile(CHROME, [
    '--headless=new', '--password-store=basic', '--no-sandbox', '--disable-gpu', '--autoplay-policy=no-user-gesture-required',
    `--user-data-dir=${path.join(dir, 'profile')}`, '--remote-debugging-port=0',
    `http://127.0.0.1:${server.address().port}/`,
  ], { timeout: 35000, env: { ...process.env, TMPDIR: tmpBase } }, () => {});

  try {
    await Promise.race([donePromise, new Promise((r) => setTimeout(r, 28000))]);
  } finally {
    chrome.kill('SIGKILL');
    server.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
  return { segs, playlistReqs, report };
}

test('S3-C1. headless Chrome Event-HLS transcode (1 s init + 2 s GOP): fast first-frame, early reload, 0 stalls & 0 buffer holes over 15 s',
  { skip: (!CHROME && 'no Chromium') || (!HAVE_FFMPEG && 'no ffmpeg') }, async () => {
    const { segs, playlistReqs, report } = await runChromePlayback({
      duration: 18,
      gopSeconds: 2,
      initTime: 1,
      revealScheduleMs: (i) => i * 250,
      targetPlaySeconds: 15.0,
    });
    assert.ok(segs[0].duration >= 0.85 && segs[0].duration <= 1.25, `seg 0 ~1 s (${segs[0].duration})`);
    assert.ok(segs[1].duration >= 1.8 && segs[1].duration <= 2.25, `seg 1 ~2 s (${segs[1].duration})`);
    assert.ok(report && !report.timedOut, `playback completed (${JSON.stringify(report)})`);
    assert.ok(playlistReqs.length >= 3, `early startup reloads ran (${playlistReqs})`);
    assert.ok(playlistReqs[1] < 900, `first reload arrived BEFORE 1 s seg 0 finished (${playlistReqs[1]} ms)`);
    assert.ok(report.firstFrameMs !== null && report.firstFrameMs < 3000, `fast first frame (${report.firstFrameMs} ms)`);
    assert.ok(report.currentTime >= 15.0, `played through 15 s (${report.currentTime} s)`);
    assert.equal(report.stalls, 0, `zero stalls across first 15 s (${JSON.stringify(report)})`);
    assert.equal(report.holes, 0, `zero buffer holes (${JSON.stringify(report)})`);
    assert.deepEqual(report.fatalErrors, []);
  });

test('S3-C2. headless Chrome 10 s long-GOP copy fixture (Kestrelyn regression): releases on seg 0, reloads in ~350 ms, 0 stalls across t=10 s seam & 15 s playback',
  { skip: (!CHROME && 'no Chromium') || (!HAVE_FFMPEG && 'no ffmpeg') }, async () => {
    const { segs, playlistReqs, report } = await runChromePlayback({
      duration: 24,
      gopSeconds: 10,
      initTime: null,
      revealScheduleMs: (i) => i * 300,
      targetPlaySeconds: 15.0,
    });
    assert.ok(segs[0].duration >= 9.0, `10 s long-GOP seg 0 (${segs[0].duration})`);
    assert.ok(report && !report.timedOut, `playback completed (${JSON.stringify(report)})`);
    assert.ok(playlistReqs.length >= 3, `early startup reloads ran (${playlistReqs})`);
    assert.ok(playlistReqs[1] < 900, `first reload arrived in ~350 ms instead of 10-20 s (${playlistReqs[1]} ms)`);
    assert.ok(report.firstFrameMs !== null && report.firstFrameMs < 3000, `fast first frame (${report.firstFrameMs} ms)`);
    assert.ok(report.currentTime >= 15.0, `played smoothly past 10 s seam to 15 s (${report.currentTime} s)`);
    assert.equal(report.stalls, 0, `zero stalls across 10 s GOP seam (${JSON.stringify(report)})`);
    assert.equal(report.holes, 0, `zero buffer holes (${JSON.stringify(report)})`);
    assert.deepEqual(report.fatalErrors, []);
  });

test('S3-C3. B2 regression: headless Chrome 10 s long-GOP resume (startPosition=4.0) survives initial seeking, reloads in ~350 ms, 0 stalls across t=10 s seam',
  { skip: (!CHROME && 'no Chromium') || (!HAVE_FFMPEG && 'no ffmpeg') }, async () => {
    const { segs, playlistReqs, report } = await runChromePlayback({
      duration: 24,
      gopSeconds: 10,
      initTime: null,
      revealScheduleMs: (i) => i * 300,
      startPosition: 4.0,
      targetPlaySeconds: 16.0,
    });
    assert.ok(segs[0].duration >= 9.0, `10 s long-GOP seg 0 (${segs[0].duration})`);
    assert.ok(report && !report.timedOut, `playback completed (${JSON.stringify(report)})`);
    assert.ok(report.initialSeekingSeen >= 1, `hls.js fired initial startPosition seeking before positionReady (${report.initialSeekingSeen})`);
    assert.ok(playlistReqs.length >= 3, `early startup reloads survived initial seeking (${playlistReqs})`);
    assert.ok(playlistReqs[1] < 900, `first reload arrived in ~350 ms despite startPosition=4.0 (${playlistReqs[1]} ms)`);
    assert.ok(report.firstFrameMs !== null && report.firstFrameMs < 3000, `fast first frame (${report.firstFrameMs} ms)`);
    assert.ok(report.currentTime >= 16.0, `played smoothly past 10 s seam to 16 s (${report.currentTime} s)`);
    assert.equal(report.stalls, 0, `zero stalls across 10 s GOP seam (${JSON.stringify(report)})`);
    assert.equal(report.holes, 0, `zero buffer holes (${JSON.stringify(report)})`);
    assert.deepEqual(report.fatalErrors, []);
  });
