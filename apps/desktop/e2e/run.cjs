'use strict';
// End-to-end check of the desktop app against a throwaway local Clearstream server, driving the
// real Electron app with Playwright. Measures press-to-picture, the whole-film download into the
// greedy cache, seeks with the server cut off, resume, a reopen with zero fragment requests and the
// next episode. Usage (Linux, needs a display; see README "Testing"):
//   DISPLAY=:97 node e2e/run.cjs [out-dir]
// Writes screenshots and results.json to out-dir. Starts e2e/local-server.sh itself so it can cut
// the server off and bring it back.
const { _electron } = require('playwright-core');
const { spawn, execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const APP = path.resolve(__dirname, '..');
const OUT = path.resolve(process.argv[2] || path.join(os.tmpdir(), 'clearstream-desktop-e2e'));
const PORT = process.env.PORT || execFileSync(path.join(os.homedir(), '.local/bin/appdir'), ['port', 'clearstream-desktop-test']).toString().trim().split('\n')[0];
const BASE = `http://127.0.0.1:${PORT}`;
const USER = 'admin';
const PASSWORD = process.env.CLEARSTREAM_TEST_PASSWORD || 'desktop-test-password-123';
const USER_DATA = path.join(OUT, 'user-data');
// CLEARSTREAM_APP_EXECUTABLE=/path/Clearstream.AppImage tests a packaged build instead of the source tree.
const PACKAGED = process.env.CLEARSTREAM_APP_EXECUTABLE ? path.resolve(process.env.CLEARSTREAM_APP_EXECUTABLE) : null;
const results = { started: new Date().toISOString(), base: BASE, build: process.env.CLEARSTREAM_APP_EXECUTABLE || 'source', checks: [], measurements: {}, environment: {} };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const now = () => performance.now() / 1000;
fs.mkdirSync(OUT, { recursive: true });

function check(name, ok, detail = '') {
  results.checks.push({ name, ok: !!ok, detail });
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${name}${detail ? ` — ${typeof detail === 'string' ? detail : JSON.stringify(detail)}` : ''}`);
}
function measure(name, value) {
  results.measurements[name] = value;
  console.log(`     ${name}: ${JSON.stringify(value)}`);
}

// ----- the local server
let server = null;
async function serverUp() {
  try { return (await fetch(`${BASE}/healthz`)).ok; } catch { return false; }
}
async function startServer() {
  server = spawn(path.join(__dirname, 'local-server.sh'), [], { detached: true, stdio: ['ignore', fs.openSync(path.join(OUT, 'server.log'), 'a'), fs.openSync(path.join(OUT, 'server.log'), 'a')], env: { ...process.env, PORT, CLEARSTREAM_TEST_STATE: path.join(OUT, 'server-state'), CLEARSTREAM_TEST_MEDIA: process.env.CLEARSTREAM_TEST_MEDIA || path.join(os.homedir(), '.cache/clearstream-apps/desktop/media') } });
  for (let i = 0; i < 240; i++) { if (await serverUp()) return; await sleep(500); }
  throw new Error('local server did not start; see server.log');
}
function stopServer() {
  if (server) { try { process.kill(-server.pid, 'SIGKILL'); } catch { /* gone */ } server = null; }
}

// ----- the app
let fragmentRequests = 0, playlists = new Map(), lastPage = null;
async function launch(extraEnv = {}) {
  const app = await _electron.launch({ cwd: APP, ...(PACKAGED ? { executablePath: PACKAGED, args: [] } : { args: [APP] }), env: { ...process.env, CLEARSTREAM_USER_DATA: USER_DATA, ...extraEnv } });
  const page = await app.firstWindow();
  lastPage = page;
  page.on('pageerror', (e) => console.log('     pageerror:', e.message));
  page.on('request', (req) => {
    const m = /\/api\/media\/hls\/[^/]+\/([^/?]+)/.exec(req.url());
    if (m && !m[1].endsWith('.m3u8')) fragmentRequests++;
  });
  page.on('response', async (res) => {
    if (/\/api\/media\/hls\/[^/]+\/index\.m3u8/.test(res.url()) && res.ok()) {
      try { const text = await res.text(); if (/#EXT-X-ENDLIST/.test(text)) playlists.set(res.url().split('?')[0], (text.match(/#EXTINF/g) || []).length); } catch { /* navigated */ }
    }
  });
  return { app, page };
}
const shot = (page, name) => page.screenshot({ path: path.join(OUT, `${name}.png`) });

const SAMPLE = `(() => {
  const v = document.querySelector('#player-slot video');
  const bar = document.querySelector('#player-slot .player-seek');
  const out = { open: !!document.querySelector('#player-dialog[open]'), title: document.querySelector('#player-dialog')?.innerText.split('\\n').slice(0, 3).join(' | ') || '' };
  if (!v) return out;
  return Object.assign(out, { ct: v.currentTime, paused: v.paused, ended: v.ended, rs: v.readyState, pos: bar ? +bar.value : null, dur: bar ? +bar.max : null, err: v.error && v.error.code });
})()`;
async function waitPicture(page, t0, { near = null, limit = 60 } = {}) {
  let last = null;
  while (now() - t0 < limit) {
    const s = await page.evaluate(SAMPLE);
    const moving = last && s.ct > last.ct + 0.01 && !s.paused && s.rs >= 3;
    if (moving && (near == null || Math.abs(s.pos - near) < 6)) return +(now() - t0).toFixed(2);
    if (s.ct != null) last = s;
    await sleep(50);
  }
  return -1;
}
async function seek(page, position) {
  await page.evaluate((p) => {
    const b = document.querySelector('#player-slot .player-seek');
    b.value = p; b.dispatchEvent(new Event('input')); b.dispatchEvent(new Event('change'));
  }, position);
}
async function cacheState(page) {
  return page.evaluate(async () => {
    const names = (await caches.keys()).filter((n) => n.startsWith('clearstream-frag:'));
    const out = [];
    for (const n of names) {
      const keys = await (await caches.open(n)).keys();
      out.push({ name: n, entries: keys.length, media: keys.filter((r) => !/init/.test(r.url)).length });
    }
    let index = {};
    try { index = JSON.parse(localStorage.getItem('clearstream.cache.index')) || {}; } catch { /* none */ }
    return { caches: out, bytes: Object.values(index).reduce((a, e) => a + (e.bytes || 0), 0) };
  });
}
async function signIn(page) {
  await page.waitForSelector('#login-user', { state: 'visible', timeout: 30000 });
  await page.fill('#login-user', USER);
  await page.fill('#login-pass', PASSWORD);
  await page.keyboard.press('Enter');
  await page.waitForSelector('#login-user', { state: 'hidden', timeout: 30000 });
  await page.evaluate((u) => localStorage.setItem(`clearstream.rights.${u}`, '1'), USER);
}
// A library film's card plays it at once (from its resume point, if any). Returns the click time.
async function playFromLibrary(page, label) {
  await page.evaluate(() => { location.hash = '/library'; });
  const card = page.locator(`button.card[aria-label="Open ${label}"]`).first();
  await card.waitFor({ state: 'attached', timeout: 30000 });
  await card.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await page.waitForTimeout(300);
  await shot(page, 'library-before-play');
  const t0 = now();
  await card.click();
  return t0;
}
async function closePlayer(page) {
  await page.evaluate(() => document.querySelector('#player-dialog [data-close]')?.click());
  await page.waitForFunction(() => !document.querySelector('#player-dialog[open]'), null, { timeout: 10000 });
}
const mainState = (app) => app.evaluate(({ BrowserWindow }) => {
  const w = BrowserWindow.getAllWindows()[0];
  return { ...globalThis.clearstreamDesktopState(), fullscreen: w.isFullScreen(), bounds: w.getBounds(), url: w.webContents.getURL() };
});
function mpris() {
  try {
    const out = execFileSync('busctl', ['--user', 'list', '--no-legend'], { timeout: 5000 }).toString();
    return out.split('\n').map((l) => l.split(/\s+/)[0]).filter((n) => n.startsWith('org.mpris.MediaPlayer2.'));
  } catch { return []; }
}

async function main() {
  if (await serverUp()) throw new Error(`something already serves ${BASE}; stop it first (the test cuts the server off itself)`);
  fs.rmSync(USER_DATA, { recursive: true, force: true });
  fs.rmSync(path.join(OUT, 'server-state'), { recursive: true, force: true }); // fresh accounts and progress; media is reused
  results.environment.loadAverageAtStart = os.loadavg().map((n) => +n.toFixed(1));
  await startServer();
  const mprisBefore = mpris();

  // ---------- 1. First run: server address, sign in
  let { app, page } = await launch();
  await page.waitForSelector('#address', { state: 'visible' });
  await page.waitForTimeout(400);
  await shot(page, '01-first-run-connect');
  await page.fill('#address', '127.0.0.1:9');
  await page.click('#connect-btn');
  await page.waitForSelector('#connect-error', { state: 'visible', timeout: 20000 });
  check('a wrong address is explained in plain words', /Couldn’t reach/.test(await page.textContent('#connect-error')), await page.textContent('#connect-error'));
  await shot(page, '02-connect-error');
  await page.fill('#address', `127.0.0.1:${PORT}`); // no scheme: HTTPS is tried first, then HTTP
  await page.click('#connect-btn');
  await page.waitForURL(`${BASE}/**`, { timeout: 30000 });
  await page.waitForSelector('#login-user', { state: 'visible', timeout: 30000 });
  await shot(page, '03-sign-in');
  await signIn(page);
  await page.waitForTimeout(2500);
  await shot(page, '04-home');
  check('signed in and on Home', /Home/.test(await page.title()), await page.title());

  // ---------- 2. What the page sees inside the app
  const env = await page.evaluate(async () => {
    const v = document.createElement('video');
    const est = await navigator.storage.estimate();
    return {
      userAgent: navigator.userAgent,
      standalone: matchMedia('(display-mode: standalone)').matches,
      desktopBridge: window.clearstreamDesktop,
      cacheMode: localStorage.getItem('clearstream.cache.mode'),
      cacheBudgetGb: localStorage.getItem('clearstream.cache.budgetGb'),
      quotaGb: +(est.quota / 1024 ** 3).toFixed(1),
      persist: await navigator.storage.persist(),
      persisted: await navigator.storage.persisted(),
      mediaSource: typeof MediaSource !== 'undefined',
      mediaSession: 'mediaSession' in navigator,
      h264: v.canPlayType('video/mp4; codecs="avc1.640028"'),
      aac: v.canPlayType('audio/mp4; codecs="mp4a.40.2"'),
      hevc: v.canPlayType('video/mp4; codecs="hvc1.2.4.L153.B0"'),
      mseH264Aac: MediaSource.isTypeSupported('video/mp4; codecs="avc1.640028,mp4a.40.2"'),
      mseHevc: MediaSource.isTypeSupported('video/mp4; codecs="hvc1.2.4.L153.B0"'),
      ac3: v.canPlayType('audio/mp4; codecs="ac-3"'),
      av1: v.canPlayType('video/mp4; codecs="av01.0.08M.08"'),
    };
  });
  Object.assign(results.environment, env);
  console.log('     page environment:', JSON.stringify(env));
  check('the web app sees the installed app (display-mode: standalone)', env.standalone);
  check('greedy cache budget set by the app', +env.cacheBudgetGb >= 1, `${env.cacheBudgetGb} GB`);
  check('H.264 + AAC in Media Source (what the server sends)', env.mseH264Aac);

  // ---------- 3. Press Play on a library film
  const filmFragmentsBefore = fragmentRequests;
  let t0 = await playFromLibrary(page, 'Synthetic Film');
  fs.renameSync(path.join(OUT, 'library-before-play.png'), path.join(OUT, '05-library.png'));
  const pressToPicture = await waitPicture(page, t0);
  measure('press_to_picture_s', pressToPicture); // first play of this file since the server started (cold)
  check('Play shows a moving picture', pressToPicture > 0);
  await page.mouse.move(640, 400);
  await shot(page, '06-playing');
  let st = await mainState(app);
  check('display kept awake while playing', st.keepAwake);
  // Only our own player: other programs on the same session bus (a browser playing something) must
  // never be touched, so the player is picked by the film's title in its metadata.
  const mprisMeta = (name) => execFileSync('busctl', ['--user', 'get-property', name, '/org/mpris/MediaPlayer2', 'org.mpris.MediaPlayer2.Player', 'Metadata'], { timeout: 5000 }).toString();
  await sleep(1000);
  const mprisPlaying = mpris().filter((n) => !mprisBefore.includes(n)).filter((n) => { try { return /"xesam:title" s "Synthetic Film"/.test(mprisMeta(n)); } catch { return false; } });
  measure('mpris_players_added', mprisPlaying);

  // OS media controls (what media keys and the GNOME/KDE Now Playing applet use) through MPRIS.
  if (mprisPlaying.length) {
    try {
      execFileSync('busctl', ['--user', 'call', mprisPlaying[0], '/org/mpris/MediaPlayer2', 'org.mpris.MediaPlayer2.Player', 'PlayPause'], { timeout: 5000 });
      await sleep(800);
      const paused = (await page.evaluate(SAMPLE)).paused;
      const meta = mprisMeta(mprisPlaying[0]);
      check('OS media control (MPRIS PlayPause) pauses the film', paused);
      measure('mpris_metadata', meta.slice(0, 300));
      await sleep(1500);
      st = await mainState(app);
      check('display released while paused', !st.keepAwake);
      execFileSync('busctl', ['--user', 'call', mprisPlaying[0], '/org/mpris/MediaPlayer2', 'org.mpris.MediaPlayer2.Player', 'PlayPause'], { timeout: 5000 });
      await sleep(800);
      check('OS media control (MPRIS PlayPause) resumes', !(await page.evaluate(SAMPLE)).paused);
    } catch (e) { check('OS media control through MPRIS', false, String(e).slice(0, 200)); }
  } else check('an MPRIS player appears for media keys / Now Playing', false, 'no org.mpris.MediaPlayer2.* player with the film\'s title on the session bus');

  // ---------- 4. The greedy cache collects the whole film
  let whole = -1, cs = null;
  while (now() - t0 < 300) {
    cs = await cacheState(page);
    const expected = Math.max(0, ...playlists.values());
    const media = Math.max(0, ...cs.caches.map((c) => c.media));
    if (expected && media >= expected) { whole = +(now() - t0).toFixed(1); break; }
    await sleep(500);
  }
  measure('whole_film_stored_s', whole);
  measure('whole_film_cache', { ...cs, playlistFragments: Math.max(0, ...playlists.values()), mb: +(cs.bytes / 1e6).toFixed(1) });
  measure('fragment_requests_first_play', fragmentRequests - filmFragmentsBefore);
  check('whole film stored on this computer', whole > 0);

  // ---------- 5. Real fullscreen
  await page.mouse.move(600, 380);
  await page.evaluate(() => document.querySelector('#player-slot button[aria-label="Full screen"]')?.click());
  await sleep(1200);
  st = await mainState(app);
  check('the player’s Full screen button makes the window fullscreen', st.fullscreen);
  await shot(page, '07-fullscreen');
  await page.evaluate(() => document.exitFullscreen?.());
  await sleep(1200);
  check('leaving fullscreen restores the window', !(await mainState(app)).fullscreen);

  // ---------- 6. Server cut off: seeks inside the stored film
  stopServer();
  await sleep(500);
  check('server is down', !(await serverUp()));
  const offlineRequestsBefore = fragmentRequests;
  t0 = now(); await seek(page, 200);
  measure('offline_seek_to_3m20_s', await waitPicture(page, t0, { near: 200, limit: 30 }));
  t0 = now(); await seek(page, 30);
  measure('offline_seek_back_to_0m30_s', await waitPicture(page, t0, { near: 30, limit: 30 }));
  const a = await page.evaluate(SAMPLE); await sleep(5000); const b = await page.evaluate(SAMPLE);
  check('keeps playing with the server down', b.ct > a.ct + 3 && !b.paused, { from: a.pos, to: b.pos });
  measure('fragment_requests_while_offline', fragmentRequests - offlineRequestsBefore);
  await shot(page, '08-offline-playing');
  await startServer();

  // ---------- 7. Progress saved; Resume offered
  await seek(page, 90);
  await waitPicture(page, now(), { near: 90, limit: 30 });
  await sleep(4000);
  const before = await page.evaluate(SAMPLE);
  await closePlayer(page);
  await sleep(1500);
  const filmId = await page.evaluate(async () => (await (await fetch('/api/library')).json()).items.flatMap((i) => i.files || [i]).map((f) => f.media || f).find((m) => /Synthetic/.test(m.title || m.rel_path))?.id);
  // The web saves on close; a save that fails is kept on the device and retried, so allow it time.
  let saved = null;
  const tSave = now();
  while (now() - tSave < 20) {
    saved = await page.evaluate(async (id) => (await fetch(`/api/playback/${id}`)).json(), filmId);
    if (Math.abs((saved.position || 0) - before.pos) < 15) break;
    await sleep(1000);
  }
  measure('saved_position', { closedAt: before.pos, server: saved, after_s: +(now() - tSave).toFixed(1) });
  check('position saved to the server on close', Math.abs((saved.position || 0) - before.pos) < 15);
  await page.evaluate(() => { location.hash = '/home'; });
  await page.evaluate(() => { location.hash = '/library'; });
  await page.waitForFunction(() => /Synthetic Film/.test(document.querySelector('#library-continue')?.textContent || ''), null, { timeout: 20000 }).catch(() => {});
  const shelf = await page.evaluate(() => document.querySelector('#library-continue')?.textContent || '');
  check('Continue watching lists the film', /Synthetic Film/.test(shelf), shelf.slice(0, 80));
  await shot(page, '09-continue-watching');

  // Window state for the reopen check.
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setBounds({ x: 60, y: 40, width: 1180, height: 720 }));
  await sleep(800);
  await app.close();

  // ---------- 8. Reopen: remembered server, still signed in, window where it was, zero fragment requests
  ({ app, page } = await launch());
  await page.waitForURL(`${BASE}/**`, { timeout: 30000 });
  await page.waitForFunction(() => document.body.dataset.view === 'home' || !!document.querySelector('#login-user:not([hidden])'), null, { timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(1500);
  const signedIn = !(await page.isVisible('#login-user'));
  check('reopen: server remembered and still signed in', signedIn);
  st = await mainState(app);
  check('reopen: window size and position remembered', st.bounds.width === 1180 && st.bounds.height === 720, st.bounds);
  if (!signedIn) await signIn(page);
  fragmentRequests = 0;
  t0 = await playFromLibrary(page, 'Synthetic Film');
  const reopenPicture = await waitPicture(page, t0);
  await sleep(3000);
  measure('reopen_press_to_picture_s', reopenPicture);
  measure('reopen_fragment_requests', fragmentRequests);
  check('reopen: plays from the computer with zero fragment requests', reopenPicture > 0 && fragmentRequests === 0, `${fragmentRequests} requests`);
  await shot(page, '10-reopen-resumed');
  const resumedAt = (await page.evaluate(SAMPLE)).pos;
  check('reopen: resumed near the saved point', Math.abs(resumedAt - before.pos) < 20, { resumedAt, saved: before.pos });
  await closePlayer(page);

  // ---------- 9. Next episode
  await page.evaluate(() => { location.hash = '/library'; });
  // On a fresh server the show's catalog details arrive from Cinemeta first: allow time, retry the click.
  const show = page.locator('button.collection-art[aria-label="Open Larkspur"]').first();
  await show.waitFor({ state: 'attached', timeout: 60000 });
  for (let attempt = 0; attempt < 3; attempt++) {
    await show.click();
    if (await page.waitForSelector('#title-dialog[open]', { timeout: 30000 }).then(() => true, () => false)) break;
    await page.keyboard.press('Escape');
  }
  await page.waitForSelector('#title-dialog button[aria-label="Play Larkspur S01E01 720p"]', { timeout: 60000 });
  await shot(page, '11-show');
  await page.click('#title-dialog button[aria-label="Play Larkspur S01E01 720p"]');
  t0 = now();
  const epPicture = await waitPicture(page, t0);
  measure('episode_press_to_picture_s', epPicture);
  let s = await page.evaluate(SAMPLE);
  const firstTitle = s.title;
  await seek(page, Math.max(0, s.dur - 6));
  let nextTitle = '';
  const tEnd = now();
  while (now() - tEnd < 90) {
    s = await page.evaluate(SAMPLE);
    if (s.title && s.title !== firstTitle && /E2|E 2|Episode 2/.test(s.title) && s.ct > 0.5 && !s.paused) { nextTitle = s.title; break; }
    await sleep(500);
  }
  measure('next_episode', { from: firstTitle, to: nextTitle, after_s: +(now() - tEnd).toFixed(1) });
  check('the next episode plays by itself at the end', !!nextTitle);
  await page.mouse.move(640, 400);
  await shot(page, '12-next-episode');
  await closePlayer(page).catch(() => {});

  // ---------- 10. One instance; clearstream:// links reach it
  const electronBin = require('electron');
  const t1 = now();
  const second = spawn(PACKAGED || electronBin, PACKAGED ? ['clearstream://downloads'] : [APP, 'clearstream://downloads'], { env: { ...process.env, CLEARSTREAM_USER_DATA: USER_DATA }, stdio: 'ignore' });
  const code = await new Promise((r) => second.on('exit', r));
  measure('second_instance_exit_s', +(now() - t1).toFixed(2));
  await sleep(1500);
  st = await mainState(app);
  check('a second launch hands over and exits', code === 0 || code === null, `exit ${code}`);
  check('clearstream://downloads opened Downloads in the running app', /#\/downloads/.test(st.url), st.url);
  await shot(page, '13-deep-link-downloads');

  await app.close();
  stopServer();
  results.finished = new Date().toISOString();
  results.environment.loadAverageAtEnd = os.loadavg().map((n) => +n.toFixed(1));
  results.passed = results.checks.filter((c) => c.ok).length;
  results.failed = results.checks.filter((c) => !c.ok).map((c) => c.name);
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2));
  console.log(`\n${results.passed}/${results.checks.length} checks passed. Results: ${path.join(OUT, 'results.json')}`);
  process.exit(results.failed.length ? 1 : 0);
}

main().catch(async (e) => {
  console.error(e);
  await lastPage?.screenshot({ path: path.join(OUT, 'failure.png') }).catch(() => {});
  stopServer();
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify({ ...results, error: String(e.stack || e) }, null, 2));
  process.exit(2);
});
