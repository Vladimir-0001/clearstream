'use strict';
// Day 24 (docs/STREAMING.md "Day 24: the stall at an episode's start"): Kestrelyn S1E1 (a remux cut at its 10 s
// keyframes) froze 10 s in for 10 s, on beta and in a sandbox. The first playlist held one 10 s segment, and hls.js
// 1.6.13 reloaded it only 20 s later: a manifest that is a live playlist is scheduled one reload out by the playlist
// loader, then its level's load adds another. The web player (its MANIFEST_LOADED handler, where it makes the client)
// and the TV app (core.js firstReloadOnce) unschedule it at the manifest. Here the real vendored hls.js runs in headless
// Chromium against a growing EVENT playlist (TARGETDURATION 2, no media attached: only the playlist's reloads are
// timed), with each app's own code.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_first_reload.cjs
// D24_APP / D24_CORE: another app.js / TV core.js to run (the code before this change, to see it fail there).
// F1  the web player: the first reload one target duration after the first playlist (before: two)
// F2  the TV app: the same
// F3  a VOD playlist is left alone (no reloads), and so are the reloads after the first
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const { execFile } = require('node:child_process');

const CHROME = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1248/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find((p) => p && fs.existsSync(p));
const HLS = fs.readFileSync('app/static/vendor/hls.light.min.js', 'utf8');
const TD = 2;

// The web player's lines, as app.js has them where it makes its hls.js client ('' when it has none: hls.js alone).
const WEB_MARK = 'client.on(window.Hls.Events.MANIFEST_LOADED';
function webFix() {
  const source = fs.readFileSync(process.env.D24_APP || 'app/static/app.js', 'utf8');
  const at = source.indexOf(WEB_MARK);
  if (at < 0) return '';
  const end = source.indexOf('}));', at) + 4;
  return `const firstReloadOnce = (client) => { ${source.slice(at, end)} };`;
}
function tvFix() {
  const CS = require(path.resolve(process.env.D24_CORE || 'apps/tv-web/www/js/core.js'));
  return CS.firstReloadOnce ? `const firstReloadOnce = ${CS.firstReloadOnce.toString()};` : '';
}

// A server whose playlist grows by one TD-long segment per request (an encoder far ahead, as ffmpeg runs), and a page
// that loads it into hls.js. Resolves with the playlist requests' times in ms after the first.
async function reloads(fix, { vod = false, wait = 9000 } = {}) {
  const asked = [];
  const server = http.createServer((req, res) => {
    if (req.url === '/hls.js') return res.end(HLS);
    if (req.url.startsWith('/live/index.m3u8')) {
      asked.push(Date.now());
      const n = vod ? 5 : asked.length;
      const lines = ['#EXTM3U', '#EXT-X-VERSION:7', `#EXT-X-TARGETDURATION:${TD}`, '#EXT-X-MEDIA-SEQUENCE:0',
        `#EXT-X-PLAYLIST-TYPE:${vod ? 'VOD' : 'EVENT'}`, '#EXT-X-MAP:URI="init.mp4"'];
      for (let i = 0; i < n; i++) lines.push(`#EXTINF:${TD}.000000,`, `seg${String(i).padStart(5, '0')}.m4s`);
      if (vod) lines.push('#EXT-X-ENDLIST');
      res.setHeader('Content-Type', 'application/vnd.apple.mpegurl');
      return res.end(lines.join('\n') + '\n');
    }
    res.setHeader('Content-Type', 'text/html');
    res.end(`<!doctype html><html><head><title>WAIT</title></head><body><script src="/hls.js"></script><script>
      ${fix}
      const hls = new Hls({ enableWorker: false });
      if (typeof firstReloadOnce === 'function') firstReloadOnce(hls, Hls.Events);
      hls.loadSource('/live/index.m3u8');
      hls.startLoad(0);
    </script></body></html>`);
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'cs-d24-reload-'));
  const chrome = execFile(CHROME, ['--headless=new', '--password-store=basic', '--no-sandbox', '--disable-gpu', `--user-data-dir=${dir}/profile`,
    '--remote-debugging-port=0', `http://127.0.0.1:${server.address().port}/`], { timeout: 60000 }, () => {});
  try {
    await new Promise((resolve) => setTimeout(resolve, wait));
  } finally {
    chrome.kill('SIGKILL');
    server.close();
    fs.rmSync(dir, { recursive: true, force: true });
  }
  return asked.map((t) => t - asked[0]);
}

const firstGap = (times) => times[1];
// Up to 1.5 target durations: room for a loaded arm64 CI host, still short of the bug's two (1.75 and up).
const LATE = 1.5;

test('F1. the web player: hls.js reloads the first live playlist one target duration after it (before: two, a 10 s freeze 10 s into a 10 s-GOP episode)', { skip: !CHROME && 'no Chromium' }, async () => {
  const times = await reloads(webFix());
  assert.ok(times.length >= 3, `reloaded (${times})`);
  assert.ok(firstGap(times) <= TD * 1000 * LATE, `first reload ${firstGap(times)} ms after the first playlist, at most ~${TD} s (${times})`);
  assert.ok(firstGap(times) >= TD * 1000 * 0.75, `and not at once (${times})`);
});

test('F2. the TV app: the same first reload, one target duration after (before: two)', { skip: !CHROME && 'no Chromium' }, async () => {
  const times = await reloads(tvFix());
  assert.ok(times.length >= 3, `reloaded (${times})`);
  assert.ok(firstGap(times) <= TD * 1000 * LATE && firstGap(times) >= TD * 1000 * 0.75, `first reload ~${TD} s after (${times})`);
});

test('F3. hls.js\'s own rule without the fix is the bug (two target durations); a VOD playlist is never reloaded, fix or not', { skip: !CHROME && 'no Chromium' }, async () => {
  const bare = await reloads('');
  assert.ok(firstGap(bare) >= TD * 1000 * 1.75, `hls.js 1.6.13 alone: the first reload two target durations late (${bare}); if this fails, hls.js changed and firstReloadOnce may go`);
  const later = await reloads(webFix());
  const gaps = later.slice(2).map((t, i) => t - later[i + 1]);
  assert.ok(gaps.every((g) => g >= TD * 1000 * 0.75 && g <= TD * 1000 * LATE), `the reloads after it: one target duration apart, as before (${later})`);
  const vod = await reloads(webFix(), { vod: true, wait: 6000 });
  assert.equal(vod.length, 1, `a VOD playlist: fetched once (${vod})`);
});
