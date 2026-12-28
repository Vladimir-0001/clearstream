'use strict';
// Chrome's --dump-dom, over the DevTools pipe. The CI Chromium (@sparticuz, a headless shell) never returns from
// --dump-dom, so the layout tests that measured through it could not run there. This keeps their contract: open
// the page in a window of the given size, let virtual time run for the budget (pausing while files load), then
// print the document. dumpDom() is synchronous like the execFileSync call it replaces: it runs this file as a
// child process.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync, spawn } = require('node:child_process');

// The cleanup after a dump (close Chrome, remove its profile) can take about 10 s. The child gives up on the page this
// much sooner than the caller's timeout, so its cleanup still runs before the caller would SIGKILL it.
const CLEANUP_MS = 15000;

function dumpDom(chrome, url, { args = [], budget = 3000, timeout = 60000 } = {}) {
  const deadline = timeout - CLEANUP_MS;
  if (!(deadline > 0)) throw new Error(`dumpDom: timeout ${timeout} ms leaves no time for the page (cleanup needs ${CLEANUP_MS} ms)`);
  return execFileSync(process.execPath, [__filename, chrome, url, String(budget), JSON.stringify(args), String(deadline)],
    { encoding: 'utf8', timeout, killSignal: 'SIGKILL', maxBuffer: 64 << 20, stdio: ['ignore', 'pipe', 'pipe'] });
}

async function main(chrome, url, budget, args, deadline) {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-dump-dom-'));
  const proc = spawn(chrome, ['--headless=new', '--password-store=basic', '--remote-debugging-pipe', '--no-sandbox', '--disable-gpu', '--no-first-run',
    '--no-default-browser-check', '--disable-extensions', '--mute-audio', `--user-data-dir=${profile}`, ...args, 'about:blank'],
  { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
  const waiting = new Map(), handlers = new Map();
  let id = 0, buffer = '', dead;
  const exited = new Promise((resolve) => proc.once('exit', resolve));
  const gone = (why) => {
    dead = why;
    for (const { reject, method } of waiting.values()) reject(new Error(`${method}: Chrome ${why}`));
    waiting.clear();
  };
  proc.on('exit', (code, signal) => gone(`exited (${signal ?? code})`));
  proc.on('error', (e) => gone(`didn't start: ${e.message}`));
  proc.stdio[3].on('error', (e) => gone(`pipe error ${e.code}`));
  proc.stdio[4].on('error', (e) => gone(`pipe error ${e.code}`));
  proc.stdio[4].on('data', (chunk) => {
    buffer += chunk.toString('utf8');
    let at;
    while ((at = buffer.indexOf('\0')) >= 0) {
      const msg = JSON.parse(buffer.slice(0, at));
      buffer = buffer.slice(at + 1);
      if (msg.id && waiting.has(msg.id)) {
        const { resolve, reject, method } = waiting.get(msg.id);
        waiting.delete(msg.id);
        if (msg.error) reject(new Error(`${method}: ${msg.error.message}`)); else resolve(msg.result);
      } else if (msg.method) for (const fn of handlers.get(msg.method) || []) fn(msg.params);
    }
  });
  const send = (method, params = {}, sessionId = undefined) => {
    if (dead) return Promise.reject(new Error(`${method}: Chrome ${dead}`));
    return new Promise((resolve, reject) => {
      waiting.set(++id, { resolve, reject, method });
      proc.stdio[3].write(`${JSON.stringify({ id, method, params, sessionId })}\0`);
    });
  };
  const next = (method, match = () => true) => new Promise((resolve) => handlers.set(method, [(p) => { if (match(p)) resolve(p); }]));
  let step = 'starting Chrome', timer;
  // A hung Chrome must not hang this child: past the deadline it stops waiting, and the finally below still closes
  // Chrome and removes the profile.
  const late = new Promise((resolve, reject) => {
    timer = setTimeout(() => reject(new Error(`no answer from Chrome within ${deadline} ms (${step})`)), Number(deadline));
  });
  const page = async () => {
    // The window Chrome opened (about:blank) has the --window-size viewport, as --dump-dom's page does.
    const { targetInfos } = await send('Target.getTargets');
    const { targetId } = targetInfos.find((t) => t.type === 'page');
    const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
    // System Chrome's headless window ignores --window-size here and can't grow past its virtual screen, so the page
    // gets the --window-size viewport by emulation, which every Chrome honours. The size is checked, never assumed.
    const size = args.map((a) => /^--window-size=(\d+),(\d+)$/.exec(a)).find(Boolean);
    if (size) {
      const want = { width: Number(size[1]), height: Number(size[2]) };
      await send('Emulation.setDeviceMetricsOverride', { ...want, deviceScaleFactor: 0, mobile: false }, sessionId);
      const [w, h] = (await send('Runtime.evaluate',
        { expression: '[innerWidth, innerHeight]', returnByValue: true }, sessionId)).result.value;
      if (w !== want.width || h !== want.height) throw new Error(`the page is ${w}×${h}, not ${want.width}×${want.height}`);
    }
    await send('Page.enable', {}, sessionId);
    // Virtual time stays paused until the page has committed: an idle about:blank would spend the whole budget at
    // once. The budget then starts with the new document, as with --virtual-time-budget on a command-line URL.
    await send('Emulation.setVirtualTimePolicy', { policy: 'pause' }, sessionId);
    const committed = next('Page.frameNavigated', ({ frame }) => !frame.parentId && frame.url !== 'about:blank');
    const { errorText } = await send('Page.navigate', { url }, sessionId);
    if (errorText) throw new Error(`${url}: ${errorText}`);
    step = 'waiting for the page to commit';
    await committed;
    const expired = next('Emulation.virtualTimeBudgetExpired');
    await send('Emulation.setVirtualTimePolicy', { policy: 'pauseIfNetworkFetchesPending', budget: Number(budget) }, sessionId);
    step = 'waiting for the virtual-time budget';
    await expired;
    step = 'reading the page';
    const { result, exceptionDetails } = await send('Runtime.evaluate',
      { expression: 'document.documentElement.outerHTML', returnByValue: true }, sessionId);
    if (exceptionDetails || typeof result.value !== 'string') throw new Error(`reading the page: ${JSON.stringify(exceptionDetails || result)}`);
    return result.value;
  };
  try {
    process.stdout.write(await Promise.race([page(), late]));
  } finally {
    clearTimeout(timer);
    send('Browser.close').catch(() => {});
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));
    if (await Promise.race([exited.then(() => true), wait(3000).then(() => false)]) === false) {
      proc.kill('SIGKILL');
      await Promise.race([exited, wait(2000)]);
    }
    // Its helper processes can still be writing the profile for a moment after the browser exits.
    for (let i = 0; i < 20 && fs.existsSync(profile); i++) {
      try { fs.rmSync(profile, { recursive: true, force: true }); } catch { await wait(100); }
      if (fs.existsSync(profile)) await wait(100);
    }
  }
}

// Without arguments it does nothing: the preflight runs every tests/*.cjs as a test file.
if (require.main === module && process.argv.length > 2) {
  const [chrome, url, budget, args, deadline] = process.argv.slice(2);
  main(chrome, url, budget, JSON.parse(args), deadline).catch((e) => { console.error(String(e && e.stack || e)); process.exitCode = 1; });
}

module.exports = { dumpDom };
