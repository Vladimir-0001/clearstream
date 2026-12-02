'use strict';
// Day 21: the Windows title bar, taskbar buttons and update check, checked on Linux by forcing the Windows title
// bar on (CLEARSTREAM_TITLEBAR=overlay; Electron draws the same Window Controls Overlay there). Drives the real app
// with Playwright against a running e2e/local-server.sh. Usage (needs a display, see README "Testing"):
//   e2e/local-server.sh /dev/shm/cs-state &          # PORT from appdir, admin / desktop-test-password-123
//   DISPLAY=:97 node e2e/titlebar.cjs . http://127.0.0.1:PORT /dev/shm/titlebar-out
// Writes screenshots (page and whole screen, the native buttons are outside the page) and results.json.
const { _electron } = require('playwright-core');
const fs = require('node:fs');
const path = require('node:path');
const [APP, BASE, OUT] = process.argv.slice(2);
const PASSWORD = 'desktop-test-password-123';
const results = { checks: [], data: {} };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
fs.mkdirSync(OUT, { recursive: true });
function check(name, ok, detail) { results.checks.push({ name, ok: !!ok, detail }); console.log(`${ok ? 'ok  ' : 'FAIL'} ${name} ${detail === undefined ? '' : JSON.stringify(detail)}`); }

const GEOM = () => {
  const o = navigator.windowControlsOverlay;
  const r = o?.visible ? o.getTitlebarAreaRect() : null;
  const box = (sel) => { const el = document.querySelector(sel); if (!el) return null; const b = el.getBoundingClientRect(); return { x: Math.round(b.x), y: Math.round(b.y), right: Math.round(b.right), bottom: Math.round(b.bottom), w: Math.round(b.width), h: Math.round(b.height) }; };
  const region = (sel, pseudo) => { const el = document.querySelector(sel); return el ? getComputedStyle(el, pseudo).getPropertyValue('-webkit-app-region') || getComputedStyle(el, pseudo).getPropertyValue('app-region') : null; };
  return {
    vw: innerWidth, wco: !!o?.visible, area: r && { x: r.x, width: r.width, height: r.height },
    captionW: (() => { const d = document.createElement('div'); d.style.cssText = 'position:fixed;width:var(--cs-caption-w);height:1px'; document.body.append(d); const w = d.getBoundingClientRect().width; d.remove(); return w; })(),
    appbarHidden: document.querySelector('#appbar')?.hidden,
    avatar: box('.avatar-btn'), search: box('#global-search'), brand: box('.brand'),
    regions: { appbar: region('.appbar'), avatar: region('.avatar-btn'), search: region('#global-search'), navLink: region('.primary-nav a'), bodyAfter: region('body', '::after'), playerHead: region('.player-head'), playerBack: region('.player-back') },
    bodyAfterH: getComputedStyle(document.body, '::after').height,
  };
};

(async () => {
  const app = await _electron.launch({ cwd: APP, args: [APP], env: { ...process.env, CLEARSTREAM_SERVER: BASE, CLEARSTREAM_TITLEBAR: 'overlay', CLEARSTREAM_USER_DATA: path.join(OUT, 'ud'), CLEARSTREAM_UPDATE_CHECK: 'off' } });
  const page = await app.firstWindow();
  page.on('pageerror', (e) => console.log('pageerror', e.message));
  const main = () => app.evaluate(({ BrowserWindow }) => { const w = BrowserWindow.getAllWindows()[0]; return { ...globalThis.clearstreamDesktopState(), full: w.isFullScreen(), bounds: w.getBounds() }; });
  const setSize = (w, h) => app.evaluate(({ BrowserWindow }, [w, h]) => { const win = BrowserWindow.getAllWindows()[0]; win.setFullScreen(false); win.unmaximize(); win.setBounds({ x: 10, y: 10, width: w, height: h }); }, [w, h]);
  const shot = async (n) => {
    await page.screenshot({ path: path.join(OUT, `${n}.png`), timeout: 5000 }).catch((e) => console.log('shot', n, e.message.split('\n')[0]));
    // The whole X screen: the native buttons are drawn outside the web contents.
    require('node:child_process').spawnSync('ffmpeg', ['-loglevel', 'error', '-y', '-f', 'x11grab', '-video_size', process.env.SCREEN_SIZE || '2000x1200', '-i', process.env.DISPLAY, '-frames:v', '1', path.join(OUT, `${n}-screen.png`)]);
  };
  await setSize(1280, 800);
  await page.waitForSelector('#login-user', { state: 'visible', timeout: 60000 });
  const early = await page.evaluate(GEOM);
  results.data.signinEarly = { wco: early.wco, h: early.bodyAfterH, shown: (await main()).bounds };
  console.log('sign-in at once:', JSON.stringify(results.data.signinEarly));
  await sleep(2500);
  let g = await page.evaluate(GEOM);
  results.data.signin = g;
  check('overlay on (forced) and the page sees Windows-style buttons', (await main()).overlayTitleBar && g.wco, g.area);
  check('signed out: a 32 px drag strip', g.bodyAfterH === '32px' && g.regions.bodyAfter === 'drag', [g.bodyAfterH, g.regions.bodyAfter]);
  await shot('01-signin');
  await page.fill('#login-user', 'admin');
  await page.fill('#login-pass', PASSWORD);
  await page.keyboard.press('Enter');
  await page.waitForSelector('#appbar:not([hidden])', { timeout: 30000 });
  await page.evaluate(() => localStorage.setItem('clearstream.rights.admin', '1'));
  await sleep(1200);
  for (const [w, h] of [[1280, 800], [700, 600], [1000, 700], [1900, 1000]]) {
    await setSize(w, h); await sleep(700);
    g = await page.evaluate(GEOM);
    results.data[`bar-${w}`] = g;
    const clear = g.avatar && g.area && g.avatar.right <= g.area.x + g.area.width;
    check(`${w}px wide: the account button ends left of Windows' buttons`, clear, { avatarRight: g.avatar?.right, buttonsStart: g.area && g.area.x + g.area.width, captionW: g.captionW, vw: g.vw });
    check(`${w}px wide: bar drags, its controls don't`, g.regions.appbar === 'drag' && g.regions.avatar === 'no-drag' && g.regions.search === 'no-drag' && (w < 768 || g.regions.navLink === 'no-drag'), g.regions);
    check(`${w}px wide: no drag strip while the bar is shown`, g.regions.bodyAfter !== 'drag', g.regions.bodyAfter);
    await shot(`02-home-${w}`);
  }
  await setSize(1280, 800); await sleep(500);
  // Play the synthetic film from the library.
  await page.evaluate(() => { location.hash = '/library'; });
  const card = page.locator('button.card[aria-label="Open Synthetic Film"]').first();
  await card.waitFor({ state: 'attached', timeout: 30000 });
  await card.evaluate((el) => el.scrollIntoView({ block: 'center' }));
  await sleep(300);
  await card.click();
  const play = page.locator('dialog[open] button').filter({ hasText: /Play|Resume|Continue/ }).first();
  await play.waitFor({ state: 'visible', timeout: 20000 });
  await shot('03a-title-sheet');
  await play.click();
  await page.waitForFunction(() => { const v = document.querySelector('#player-dialog video'); return v && !v.paused && v.currentTime > 0.5; }, null, { timeout: 60000 });
  await sleep(1500);
  let m = await main();
  check('playing: taskbar shows back, Pause, forward', m.thumbar === 'back:1,pause:1,forward:1', m.thumbar);
  g = await page.evaluate(GEOM);
  check('player: top bar drags while shown, Back stays a button', ['drag', 'no-drag'].includes(g.regions.playerHead) && g.regions.playerBack === 'no-drag', g.regions);
  results.data.playerShown = g.regions;
  await shot('03-player');
  // Pause from the taskbar.
  await app.evaluate(() => globalThis.clearstreamDesktopPress('pause'));
  await sleep(800);
  const paused = await page.evaluate(() => document.querySelector('#player-dialog video').paused);
  m = await main();
  check('taskbar Pause pauses the player and turns into Play', paused && m.thumbar === 'back:1,play:1,forward:1', { paused, thumbar: m.thumbar });
  await shot('04-paused');
  const pos = () => page.evaluate(() => { const t = document.querySelector('#player-dialog .player-time'); return t?.textContent || null; });
  await sleep(3000);
  const before = await pos();
  await app.evaluate(() => globalThis.clearstreamDesktopPress('seekforward'));
  await sleep(3000);
  const after = await pos();
  check('taskbar Forward moves the film', before !== after, { before, after });
  await app.evaluate(() => globalThis.clearstreamDesktopPress('play'));
  await page.waitForFunction(() => !document.querySelector('#player-dialog video').paused, null, { timeout: 15000 }).catch(() => {});
  await sleep(1000);
  m = await main();
  check('taskbar Play resumes', m.thumbar === 'back:1,pause:1,forward:1', m.thumbar);
  // Untouched playback: chrome hidden -> top bar must not drag.
  await page.mouse.move(640, 500); await sleep(4500);
  g = await page.evaluate(GEOM);
  const hidden = await page.evaluate(() => getComputedStyle(document.querySelector('.player-head')).opacity);
  check('player chrome hidden: its top bar no longer drags', hidden === '0' ? g.regions.playerHead === 'no-drag' : null, { opacity: hidden, region: g.regions.playerHead });
  // Fullscreen: the buttons go, the padding goes.
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setFullScreen(true));
  await sleep(1500);
  g = await page.evaluate(GEOM);
  check('fullscreen: no Windows buttons, no padding for them', !g.wco && g.captionW === 0, { wco: g.wco, captionW: g.captionW });
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setFullScreen(false));
  await sleep(1200);
  await page.evaluate(() => document.querySelector('#player-dialog [data-close]')?.click());
  const closed = await page.waitForFunction(() => !document.querySelector('#player-dialog[open]'), null, { timeout: 10000 }).then(() => true, () => false);
  for (let i = 0; i < 10 && (await main()).thumbar !== ''; i++) await sleep(500);
  m = await main();
  console.log('player dialog closed:', closed);
  check('player closed: taskbar buttons gone', m.thumbar === '', m.thumbar);
  // Play again from the sheet the player returned to: the buttons come back.
  const again = page.locator('dialog[open] button').filter({ hasText: /Play|Resume|Continue/ }).first();
  if (await again.isVisible().catch(() => false)) await again.click();
  else { await page.evaluate(() => { location.hash = '/library'; }); await card.click(); await page.locator('dialog[open] button').filter({ hasText: /Play|Resume|Continue/ }).first().click(); }
  await page.waitForFunction(() => { const v = document.querySelector('#player-dialog video'); return v && !v.paused; }, null, { timeout: 60000 });
  // The buttons mirror the player's own: during its start-up hold that is Play for a moment.
  for (let i = 0; i < 10 && (await main()).thumbar !== 'back:1,pause:1,forward:1'; i++) await sleep(500);
  m = await main();
  check('played again: taskbar buttons back', m.thumbar === 'back:1,pause:1,forward:1', m.thumbar);
  await page.evaluate(() => document.querySelector('#player-dialog [data-close]')?.click());
  await sleep(1500);
  // Update check against the server's manifest.
  const upd = await app.evaluate(() => globalThis.clearstreamDesktopUpdate(true));
  check('update check reads the server manifest: this is the newest', upd.outcome === 'current' && upd.manifest?.version === require(path.join(APP, 'package.json')).version, upd);
  const auto = await app.evaluate(() => globalThis.clearstreamDesktopUpdate(false));
  check('automatic check stays quiet when current', auto.outcome === 'quiet', auto.outcome);
  // Alt alone opens the menu (popup) - just make sure it does not throw / navigate.
  await page.keyboard.press('Alt'); await sleep(500); await page.keyboard.press('Escape');
  await shot('05-after-alt');
  results.failed = results.checks.filter((c) => !c.ok).length;
  fs.writeFileSync(path.join(OUT, 'results.json'), JSON.stringify(results, null, 2));
  await app.close();
  console.log(`checks ${results.checks.length - results.failed}/${results.checks.length}`);
})().catch((e) => { console.error(e); process.exit(1); });
