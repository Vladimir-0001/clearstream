'use strict';
// Same click, same server: the desktop app vs Google Chrome with the greedy cache forced on.
// Prints press-to-picture, when the first fragment was requested and when all 40 fragments of the
// synthetic film were stored. Needs e2e/local-server.sh running and Google Chrome installed.
//   DISPLAY=:97 node e2e/compare-chrome.cjs electron|chrome <fresh-profile-dir>
const pw = require('playwright-core');
const BASE = process.env.CLEARSTREAM_BASE || 'http://127.0.0.1:20010';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const [kind, ud] = process.argv.slice(2);
  let app, page, browser;
  if (kind === 'electron') {
    app = await pw._electron.launch({ args: ['.'], env: { ...process.env, CLEARSTREAM_USER_DATA: ud, CLEARSTREAM_SERVER: BASE } });
    page = await app.firstWindow();
  } else {
    browser = await pw.chromium.launchPersistentContext(ud, { executablePath: '/usr/bin/google-chrome', headless: false, viewport: { width: 1280, height: 800 } });
    page = browser.pages()[0] || await browser.newPage();
    await page.goto(`${BASE}/`);
  }
  await page.waitForSelector('#login-user', { state: 'visible', timeout: 20000 }).catch(() => {});
  if (await page.isVisible('#login-user')) { await page.fill('#login-user', 'admin'); await page.fill('#login-pass', 'desktop-test-password-123'); await page.keyboard.press('Enter'); await page.waitForSelector('#login-user', { state: 'hidden' }); }
  await page.evaluate(async () => {
    localStorage.setItem('clearstream.rights.admin', '1');
    localStorage.setItem('clearstream.cache.mode', 'on');
    localStorage.setItem('clearstream.cache.budgetGb', '4');
    for (const n of await caches.keys()) await caches.delete(n);
    localStorage.removeItem('clearstream.cache.index');
    const s = await (await fetch('/api/auth/session')).json();
    await fetch('/api/playback/2', { method: 'PUT', headers: { 'content-type': 'application/json', 'x-csrf-token': s.csrf_token }, body: JSON.stringify({ position: 0, duration: 240 }) });
  });
  await page.reload();
  await page.evaluate(() => { location.hash = '/library'; });
  await page.waitForSelector('button.card[aria-label="Open Synthetic Film"]');
  await sleep(2000);
  let first = null;
  page.on('request', (r) => { if (!first && /\/hls\/[^/]+\/(init|seg)/.test(r.url())) first = Date.now(); });
  const t0 = Date.now();
  await page.click('button.card[aria-label="Open Synthetic Film"]');
  let picture = -1, whole = -1, last = null;
  while (Date.now() - t0 < 240000) {
    const s = await page.evaluate(async () => {
      const v = document.querySelector('#player-slot video');
      let media = 0; for (const n of (await caches.keys()).filter((n) => n.startsWith('clearstream-frag:'))) media += (await (await caches.open(n)).keys()).filter((r) => !/init/.test(r.url)).length;
      return { ct: v?.currentTime ?? null, paused: v?.paused, rs: v?.readyState, media };
    });
    if (picture < 0 && last && s.ct > last.ct + 0.01 && !s.paused && s.rs >= 3) picture = (Date.now() - t0) / 1000;
    if (s.media >= 40) { whole = (Date.now() - t0) / 1000; break; }
    last = s;
    await sleep(100);
  }
  console.log(JSON.stringify({ kind, picture, firstFragmentRequest: first ? (first - t0) / 1000 : null, whole }));
  await (app || browser).close();
})().catch((e) => { console.error(e); process.exit(1); });
