// A title-sheet browser harness for node tests (not a test file itself; docs/SANDBOX.md "Day 4: the sheet browser").
// Headless Chrome runs the whole real web app (app/static: index.html, app.js, styles) with every API request answered
// by the test, so focus and announcement tests see what a keyboard or screen-reader user gets: real Tab and Enter
// key presses, real clicks, the real focus order, and every change of a live region with its time.
//
// It speaks the DevTools protocol over a pipe (--remote-debugging-pipe): no server, no port, no npm package.
//
//   const { launch, chrome } = require('./sheet_browser.js');
//   const b = await launch({ answers: { '/api/entertainment/title/series/tt1': title } });
//   await b.open('#/title/series/tt1');
//   await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="1:1"]'));
//   await b.click('[data-ep="1:2"] [data-row=again]');
//   assert.equal((await b.focused()).row, 'again');
//   assert.deepEqual((await b.announcements()).map((a) => a.text), [...]);
//   await b.close();
//
// `answers`: { path: body | reply(status, body) | (req) => either }, matched on the path with its query first, then
// without it; a function gets { method, path, query, body } (and may be async, to hold an answer back). Unanswered API paths get a 404 and are listed in
// `b.unanswered`. Start-up calls (session, Home's rows, status) have empty defaults: a signed-in member, no rows.
// `outside`: { 'https://host/path': text(html, 'text/html') | failed(reason) | () => either }, the few addresses off the
// app's origin a test stands in for (#287: YouTube's player frame), matched like `answers` on the whole address, then
// without its query. Every other outside request is refused (BlockedByClient), so no test reaches the internet.
'use strict';
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const STATIC = process.env.CS_STATIC_DIR || path.join(__dirname, '..', 'app', 'static'); // CS_STATIC_DIR: another tree's app/static (a "fail-before" run on the base)
const ORIGIN = 'http://clearstream.test';
const REPLY = Symbol('reply');
const DROP = Symbol('drop'); // an answer that breaks the connection instead (Fetch.failRequest)
// An answer with its own status (a body alone is a 200).
const reply = (status, json = null, headers = []) => ({ [REPLY]: true, status, json, headers });
// A 200 that isn't JSON (round 11: a subtitle track's WebVTT), sent as it is with its own type.
const text = (body, type = 'text/plain') => ({ [REPLY]: true, status: 200, raw: body, type });
// No answer at all: the request fails as a dropped connection would (#44 R1: the page's fetch rejects).
const failed = (reason = 'ConnectionReset') => ({ [REPLY]: true, fail: reason });

const chrome = () => [process.env.CHROME, '/opt/google/chrome/chrome',
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find((p) => p && fs.existsSync(p)) ?? null;

const DEFAULTS = {
  '/api/auth/session': { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false },
  '/api/follows': [], '/api/follows/new': [], '/api/entertainment/watchlist': [], '/api/playback': [],
  '/api/entertainment/recommendations': { hero: null, rows: [] },
  '/api/library': { items: [], total: 0, page: 1, page_size: 24 },
  '/api/health': { counts: { ok: 0, warning: 0, bad: 0, unreadable: 0, unchecked: 0 }, total: 0, version: 1, checking: null, items: [] },
  '/api/system/status': { version: 'test', qbittorrent: 'ok', storage: [], min_free_bytes: 0, index: { running: false, items: 0 }, sources: { checked: 0, failing: [] }, legal_notice: '' },
};

const MIME = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.woff2': 'font/woff2', '.json': 'application/json', '.webmanifest': 'application/manifest+json' };

// What the page records for the test: every live region's text when it changes, and its errors: uncaught exceptions,
// unhandled rejections and every console.error call (day 37: before, a page that logged console.error passed a test's
// "no console error" check; docs/SANDBOX.md "Day 37: the sheet browser sees console.error").
const INIT = `(() => {
  const log = window.__sbxLive = [];
  const errors = window.__sbxErrors = [];
  addEventListener('error', (e) => errors.push(String(e.message)));
  addEventListener('unhandledrejection', (e) => errors.push(String(e.reason?.stack || e.reason)));
  const said = (v) => {
    if (v instanceof Error) return v.stack || String(v);
    if (v && typeof v === 'object') { try { return JSON.stringify(v); } catch { return String(v); } }
    return String(v);
  };
  const consoleError = console.error;
  console.error = function (...args) {
    errors.push('console.error: ' + args.map(said).join(' '));
    return consoleError.apply(this, args);
  };
  const last = new WeakMap();
  const name = (el) => el.id ? '#' + el.id : el.tagName.toLowerCase() + (el.className ? '.' + String(el.className).trim().split(/\\s+/).join('.') : '');
  const look = () => {
    for (const el of document.querySelectorAll('[aria-live], [role=status], [role=alert], [role=log]')) {
      const text = (el.textContent || '').replace(/\\s+/g, ' ').trim();
      if (last.get(el) === text) continue;
      const first = !last.has(el);
      last.set(el, text);
      if (first && !text) continue; // a region arriving empty is not an announcement
      log.push({ t: performance.now(), region: name(el), role: el.getAttribute('role') || 'live', text });
    }
  };
  const start = () => new MutationObserver(look).observe(document.documentElement, { subtree: true, childList: true, characterData: true });
  if (document.documentElement) start(); else addEventListener('DOMContentLoaded', start);
})();`;

// Key codes Input.dispatchKeyEvent needs for keys that aren't text.
const KEYS = { Tab: 9, Enter: 13, Escape: 27, ' ': 32, Space: 32, ArrowLeft: 37, ArrowUp: 38, ArrowRight: 39, ArrowDown: 40, Home: 36, End: 35 };

// 12-28: no CDP call waits forever. A page that never answered (a renderer starved under load, a dialog, a promise
// that never settles) left node --test files waiting in ep_poll with Chrome alive, one for 48 min, never red
// (docs/SANDBOX.md "12-28: a stuck sheet-browser file ends red"). Each call now fails after SB_CDP_LIMIT_MS, naming
// the method, so the test's finally closes Chrome; a file still open after SB_FILE_LIMIT_MS ends red (see arm()).
const CDP_LIMIT = Number(process.env.SB_CDP_LIMIT_MS) || 60000;
const FILE_LIMIT = Number(process.env.SB_FILE_LIMIT_MS) || 12 * 60000;
const secs = (ms) => `${+(ms / 1000).toFixed(1)} s`;

class Cdp {
  constructor(proc) {
    this.proc = proc; this.id = 0; this.waiting = new Map(); this.handlers = new Map(); this.buffer = '';
    // Chrome gone (it failed to start, or crashed): every pending call fails with that, instead of an uncaught
    // pipe error that would skip the test's cleanup.
    // Chrome's last words (the tail of its stderr) ride along, so a browser that dies says why: 12-25 a gate's Chrome
    // went away at start with nothing but "pipe error ECONNRESET" (bugfinder #119).
    this.said = '';
    proc.stderr?.setEncoding('utf8'); // a character split across two chunks stays whole
    proc.stderr?.on('data', (text) => { this.said = (this.said + text).slice(-4000); });
    const gone = (why) => {
      this.dead = why;
      for (const { reject, method } of [...this.waiting.values()]) reject(new Error(`${method}: Chrome ${why}`));
      this.waiting.clear();
    };
    proc.stdio[3].on('error', (e) => gone(`pipe error ${e.code}`));
    proc.stdio[4].on('error', (e) => gone(`pipe error ${e.code}`));
    proc.on('exit', (code, signal) => gone(`exited (${signal ?? code})`));
    proc.on('error', (e) => gone(`didn't start: ${e.message}`));
    proc.stdio[4].on('data', (chunk) => {
      this.buffer += chunk.toString('utf8');
      let at;
      while ((at = this.buffer.indexOf('\0')) >= 0) {
        const msg = JSON.parse(this.buffer.slice(0, at));
        this.buffer = this.buffer.slice(at + 1);
        if (msg.id && this.waiting.has(msg.id)) {
          const { resolve, reject, method } = this.waiting.get(msg.id);
          if (msg.error) reject(new Error(`${method}: ${msg.error.message}`)); else resolve(msg.result);
        } else if (msg.method) {
          for (const fn of this.handlers.get(msg.method) || []) fn(msg.params, msg.sessionId);
        }
      }
    });
  }
  lastWords() {
    const last = this.said.trim().split('\n').slice(-3).join(' / ').slice(-600);
    return last && `it said: ${last}`;
  }
  send(method, params = {}, sessionId = undefined) {
    const id = ++this.id;
    if (this.dead) return Promise.reject(new Error(`${method}: Chrome ${this.dead}`));
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.waiting.delete(id);
        reject(new Error(`sheet_browser: Chrome didn't answer ${method} in ${secs(CDP_LIMIT)} (a stuck page or a starved browser)`));
      }, CDP_LIMIT);
      const done = (fn) => (v) => { clearTimeout(timer); this.waiting.delete(id); fn(v); };
      this.waiting.set(id, { resolve: done(resolve), reject: done(reject), method, timer });
      this.proc.stdio[3].write(`${JSON.stringify({ id, method, params, sessionId })}\0`);
    });
  }
  on(method, fn) { this.handlers.set(method, [...(this.handlers.get(method) || []), fn]); }
}

// Every exit path takes the browser and its profile with it (12-24: 54 profiles, 4.2 GB, were left in /tmp). close() is
// the usual way; a test that fails before it, process.exit() (--test-force-exit), an uncaught error, or SIGTERM, SIGINT
// or SIGHUP end here instead. `timeout` and a cancelled `node --test` file get SIGTERM, which killed the file without
// any cleanup before. Only SIGKILL can't be caught (the day 37 marker leaves that profile to the host helper's Clean up).
const live = new Set();
const pause = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
const reap = () => {
  for (const b of live) {
    live.delete(b);
    try { b.proc?.kill('SIGKILL'); } catch {}
    // Its helper processes can still be writing the profile for a moment after the browser goes.
    for (let i = 0; i < 20 && fs.existsSync(b.profile); i++) {
      try { fs.rmSync(b.profile, { recursive: true, force: true }); } catch { pause(100); continue; }
      if (fs.existsSync(b.profile)) pause(100);
    }
  }
};
let guarded = false;
const guard = () => {
  if (guarded) return;
  guarded = true;
  process.on('exit', reap);
  for (const sig of ['SIGTERM', 'SIGINT', 'SIGHUP']) {
    const on = () => {
      reap();
      // Alone, the file still dies of the signal (its exit status says so); a test's own handler decides otherwise.
      if (process.listenerCount(sig) === 1) { process.removeListener(sig, on); process.kill(process.pid, sig); }
    };
    process.on(sig, on);
  }
};
// What every open browser is still waiting for, for the messages below.
const pending = () => [...live].flatMap((b) => [...(b.cdp?.waiting.values() ?? [])].map((w) => w.method)).join(', ') || 'no CDP call';
// A file that ran SB_FILE_LIMIT_MS from its first launch with a browser still open ends red, saying so: a test stuck
// outside any CDP call (an await that never settles) kept it up forever before. Unref'd, so it never holds a file up.
let backstop;
const arm = () => {
  if (backstop) return;
  backstop = setTimeout(() => {
    if (!live.size) return;
    process.stderr.write(`sheet_browser: this file still had Chrome open ${secs(FILE_LIMIT)} after its first launch `
      + `(waiting for: ${pending()}); closing it and ending the file red\n`);
    reap();
    process.exit(1);
  }, FILE_LIMIT);
  backstop.unref();
};
// Under node --test: a test that timed out (--test-timeout) never reaches its finally, and its Chrome's pipes kept the
// file up after its last test. Once the file's tests are done, the browsers still open stop holding it up (unref):
// the file's own after() hooks can still close them, and the exit reap above takes any left over.
// Only in a file that is itself a node:test file: NODE_TEST_CONTEXT also reaches the plain node processes a test starts
// (tests/sheet_browser_cleanup.cjs's), and loading node:test there turned them into test files.
const testFile = () => {
  try { return /\bnode:test\b/.test(fs.readFileSync(require.main?.filename ?? '', 'utf8')); } catch { return false; }
};
if (process.env.NODE_TEST_CONTEXT && testFile()) {
  try {
    require('node:test').after(() => {
      if (!live.size) return;
      process.stderr.write(`sheet_browser: ${live.size} browser(s) still open after the file's tests (a test timed out `
        + `or never called close(); waiting for: ${pending()}); they go when the file exits\n`);
      for (const b of live) {
        b.proc?.stderr?.unref?.(); // Like the DevTools pipes, stderr must not keep a timed-out file alive.
        try { b.proc?.unref(); b.proc?.stdio[3]?.unref?.(); b.proc?.stdio[4]?.unref?.(); } catch {}
        for (const w of b.cdp?.waiting.values() ?? []) w.timer?.unref?.();
      }
    });
  } catch {}
}

async function launch({ answers = {}, viewport = { width: 1280, height: 800 }, mobile = false, storage = {}, timeout = 15000, args = [], staticDir = STATIC, outside = {} } = {}) {
  const binary = chrome();
  if (!binary) throw new Error('sheet_browser: no Chrome or Chromium (set CHROME)');
  // Chrome's sockets (its profile's and its TMPDIR's) must fit a unix socket path (108 bytes): under a long TMPDIR
  // (a scratch folder's) it won't start, so it gets a short one.
  const tmp = os.tmpdir().length > 60 ? '/tmp' : os.tmpdir();
  const profile = fs.mkdtempSync(path.join(tmp, 'cs-sheet-browser-'));
  // Day 37: marks the profile as ours, so the host helper's Clean up may remove it if a crash left it on /dev/shm.
  // It names this very folder ("<device>:<inode>"), so a copy doesn't count, and appears whole (written, then renamed).
  const made = fs.statSync(profile, { bigint: true });
  fs.writeFileSync(path.join(profile, '.clearstream-cleanable.new'), `${made.dev}:${made.ino}`);
  fs.renameSync(path.join(profile, '.clearstream-cleanable.new'), path.join(profile, '.clearstream-cleanable'));
  const entry = { proc: null, profile };
  live.add(entry);
  guard();
  arm();
  const proc = spawn(binary, ['--headless=new', '--password-store=basic', '--remote-debugging-pipe', '--no-sandbox', '--disable-gpu', '--no-first-run',
    '--no-default-browser-check', '--disable-extensions', '--mute-audio', `--user-data-dir=${profile}`, ...args, 'about:blank'],
  { stdio: ['ignore', 'ignore', 'pipe', 'pipe', 'pipe'], env: { ...process.env, TMPDIR: tmp } });
  entry.proc = proc;
  const cdp = new Cdp(proc);
  entry.cdp = cdp;
  const requests = [], unanswered = [];
  let session;
  const send = (method, params) => cdp.send(method, params, session);
  const answer = async (p) => {
    const url = new URL(p.request.url);
    if (url.origin !== ORIGIN) {
      const found = outside[url.origin + url.pathname + url.search] ?? outside[url.origin + url.pathname];
      const got = typeof found === 'function' ? await found({ url: url.href }) : found;
      if (!got?.[REPLY]) return cdp.send('Fetch.failRequest', { requestId: p.requestId, errorReason: 'BlockedByClient' }, session);
      if (got.fail) return cdp.send('Fetch.failRequest', { requestId: p.requestId, errorReason: got.fail }, session);
      return cdp.send('Fetch.fulfillRequest', { requestId: p.requestId, responseCode: got.status,
        responseHeaders: [{ name: 'Content-Type', value: got.type ?? 'text/plain' }, { name: 'Cache-Control', value: 'no-store' }],
        body: Buffer.from(got.raw ?? '').toString('base64') }, session);
    }
    const method = p.request.method, route = url.pathname, query = url.search;
    let status = 200, body, type = 'application/json', headers = [];
    // A file from app/static, unless the test answers it itself (a lazy page's file failing to load: #395's review).
    if (!(route in answers) && (route === '/' || route === '/index.html' || route.startsWith('/static/'))) {
      const file = path.join(staticDir, route === '/' ? 'index.html' : route.slice('/static/'.length));
      if (file.startsWith(staticDir) && fs.existsSync(file) && fs.statSync(file).isFile()) {
        body = fs.readFileSync(file); type = MIME[path.extname(file)] ?? 'application/octet-stream';
        // The server leaves the public demo's parts out for everybody else (app/playeronly.py), so the page here has none.
        if (path.basename(file) === 'index.html') body = Buffer.from(body.toString('utf8').replace(/<!--demo-->[^]*?<!--\/demo-->/g, ''));
      } else { status = 404; body = Buffer.from(''); }
    } else {
      const req = { method, path: route, query, body: p.request.postData ? safeJson(p.request.postData) : null };
      // Headers ride along unseen (non-enumerable), so tests that deep-equal a whole request keep their shape (d36 R4).
      Object.defineProperty(req, 'headers', { value: p.request.headers });
      requests.push(req);
      const found = answers[route + query] ?? answers[route] ?? (method === 'GET' ? DEFAULTS[route] : undefined);
      let got = typeof found === 'function' ? await found(req) : found;
      // DROP: the connection breaks with no answer at all (a dropped Wi-Fi link or a NAS restarting).
      if (got === DROP) return cdp.send('Fetch.failRequest', { requestId: p.requestId, errorReason: 'ConnectionReset' }, session);
      if (got === undefined) {
        if (method !== 'GET' && /\/(diagnostic|stats)$/.test(route)) got = reply(204);
        else { unanswered.push(`${method} ${route}${query}`); got = reply(404, { detail: 'Not found' }); }
      }
      if (got?.[REPLY] && got.fail) return cdp.send('Fetch.failRequest', { requestId: p.requestId, errorReason: got.fail }, session);
      const shaped = !!got?.[REPLY];
      status = shaped ? got.status : 200;
      body = Buffer.from(status === 204 ? '' : shaped && got.raw != null ? got.raw : JSON.stringify(shaped ? got.json : got));
      if (shaped && got.type) type = got.type;
      if (shaped && got.headers) headers = got.headers;
    }
    if (!headers.some(h => h.name.toLowerCase() === 'cache-control')) headers = [{ name: 'Cache-Control', value: 'no-store' }, ...headers];
    return cdp.send('Fetch.fulfillRequest', { requestId: p.requestId, responseCode: status,
      responseHeaders: [{ name: 'Content-Type', value: type }, ...headers],
      body: body.toString('base64') }, session);
  };
  cdp.on('Fetch.requestPaused', (p) => { answer(p).catch((e) => { if (process.env.SB_DEBUG) console.error('ANSWER FAILED', p.request.url, String(e).slice(0, 200)); }); });
  const exited = new Promise((resolve) => proc.once('exit', resolve));
  let killedHere = false; // close() itself SIGKILLed a Chrome that outlived Browser.close by 3 s
  const close = async () => {
    // Unref'd: the race's losing timer used to hold every test file up 3 s after its last close (Chrome's own exit
    // keeps node up while that matters, and the exit reap above finishes a profile that's still there).
    const wait = (ms) => new Promise((r) => setTimeout(r, ms).unref());
    cdp.send('Browser.close').catch(() => {}); // it exits without always answering
    if (await Promise.race([exited.then(() => true), wait(3000).then(() => false)]) === false) {
      killedHere = proc.exitCode === null && proc.signalCode === null;
      proc.kill('SIGKILL');
      await Promise.race([exited, wait(2000)]);
    }
    // Its helper processes can still be writing the profile for a moment after the browser exits.
    for (let i = 0; i < 20 && fs.existsSync(profile); i++) {
      try { fs.rmSync(profile, { recursive: true, force: true }); } catch { await wait(100); }
      if (fs.existsSync(profile)) await wait(100);
    }
    // A helper process that outlives the browser may still hold its stderr open; that pipe mustn't keep node up.
    proc.stderr?.destroy();
    live.delete(entry);
  };
  try {
    const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
    ({ sessionId: session } = await cdp.send('Target.attachToTarget', { targetId, flatten: true }));
    await send('Page.enable');
    await send('Runtime.enable');
    await send('Fetch.enable', { patterns: [{ urlPattern: '*' }] });
    await send('Emulation.setDeviceMetricsOverride', { ...viewport, deviceScaleFactor: 1, mobile });
    const seed = Object.entries(storage).map(([k, v]) => `localStorage.setItem(${JSON.stringify(k)}, ${JSON.stringify(v)});`).join('');
    await send('Page.addScriptToEvaluateOnNewDocument', { source: `${INIT}\ntry { ${seed} } catch {}` });
  } catch (e) {
    await close();
    // close() has reaped it, so how Chrome ended (a signal names a kill or a crash, a number its own exit) and its last
    // stderr lines join the error. A Chrome still running 3 s after its pipe failed was killed by close() itself, and
    // says so, so the SIGKILL doesn't read as an outside or OOM kill.
    const ended = killedHere ? 'still running after 3 s, killed by the harness'
      : proc.signalCode ?? proc.exitCode ?? 'no exit code or signal seen';
    if (cdp.dead) e.message += ` (Chrome ended: ${ended}; ${cdp.lastWords() || 'it said nothing'})`;
    throw e;
  }

  const evaluate = async (fn, ...args) => {
    const expression = typeof fn === 'function' ? `(${fn})(...${JSON.stringify(args)})` : fn;
    const r = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(`in the page: ${r.exceptionDetails.exception?.description ?? r.exceptionDetails.text}`);
    return r.result.value;
  };
  const waitFor = async (fn, { timeout: limit = timeout, what = String(fn) } = {}, ...args) => {
    // The deadline holds: each evaluate races the time left, so a stalled page can't run past it and a true that
    // comes back after it doesn't pass.
    const end = Date.now() + limit;
    const late = () => new Error(`sheet_browser: timed out after ${limit} ms waiting for ${what.slice(0, 160)}`);
    for (;;) {
      let timer;
      const left = end - Date.now();
      if (left <= 0) throw late();
      const got = await Promise.race([evaluate(fn, ...args), new Promise((_, fail) => { timer = setTimeout(() => fail(late()), left); })])
        .finally(() => clearTimeout(timer));
      if (Date.now() > end) throw late();
      if (got) return got;
      await new Promise((r) => setTimeout(r, Math.max(0, Math.min(40, end - Date.now()))));
    }
  };
  const key = async (name, { shift = false } = {}) => {
    const code = KEYS[name];
    const base = { key: name === 'Space' ? ' ' : name, code: name === ' ' ? 'Space' : name, windowsVirtualKeyCode: code ?? name.toUpperCase().charCodeAt(0), modifiers: shift ? 8 : 0 };
    const text = name === 'Enter' ? '\r' : name === ' ' || name === 'Space' ? ' ' : name.length === 1 ? name : undefined;
    await send('Input.dispatchKeyEvent', { type: text ? 'keyDown' : 'rawKeyDown', ...base, ...(text ? { text } : {}) });
    await send('Input.dispatchKeyEvent', { type: 'keyUp', ...base });
  };
  const b = {
    requests, unanswered, evaluate, waitFor, key, close, send,
    // Load the app at `hash` (a fresh page each time), and wait for it to have started (or for `ready`, signed out).
    open: async (hash = '#/home', ready = () => document.querySelector('main > section:not(#view-login):not([hidden])')) => {
      const loaded = new Promise((resolve) => cdp.on('Page.loadEventFired', resolve));
      await send('Page.navigate', { url: `${ORIGIN}/${hash}` });
      let timer;
      await Promise.race([loaded, new Promise((_, fail) => { timer = setTimeout(() => fail(new Error(
        `sheet_browser: the page didn't finish loading in ${secs(CDP_LIMIT)}`)), CDP_LIMIT); })]).finally(() => clearTimeout(timer));
      await waitFor(ready, { what: 'the app to start' });
    },
    // A real click at the element's centre (focus moves as it would for the viewer).
    click: async (selector) => {
      const box = await waitFor((sel) => {
        const el = document.querySelector(sel);
        if (!el) return null;
        el.scrollIntoView({ block: 'center' });
        const r = el.getBoundingClientRect();
        return r.width && r.height ? { x: r.x + r.width / 2, y: r.y + r.height / 2 } : null;
      }, { what: `a visible ${selector}` }, selector);
      for (const type of ['mousePressed', 'mouseReleased']) await send('Input.dispatchMouseEvent', { type, ...box, button: 'left', clickCount: 1 });
    },
    // Tab (or Shift+Tab) `n` times; returns where the focus went each time.
    tab: async (n = 1, { shift = false } = {}) => {
      const out = [];
      for (let i = 0; i < n; i++) { await key('Tab', { shift }); out.push(await b.focused()); }
      return out;
    },
    // What has the focus: its tag, accessible-ish name, data-row and the episode row it is in.
    focused: () => evaluate(() => {
      const a = document.activeElement;
      if (!a || a === document.body) return { tag: 'body' };
      return { tag: a.tagName.toLowerCase(), name: (a.getAttribute('aria-label') || a.textContent || '').replace(/\s+/g, ' ').trim(),
        row: a.dataset?.row ?? null, ep: a.closest('[data-ep]')?.dataset.ep ?? null, dialog: a.closest('dialog')?.id || null };
    }),
    // Live-region changes since the page loaded (or since the last `since` mark): { region, role, text, t }.
    announcements: ({ clear = false } = {}) => evaluate((c) => { const out = [...window.__sbxLive]; if (c) window.__sbxLive.length = 0; return out; }, clear),
    // The page's errors since it loaded: uncaught exceptions, unhandled rejections, and console.error calls
    // ("console.error: <its arguments>").
    errors: () => evaluate(() => [...window.__sbxErrors]),
  };
  return b;
}

function safeJson(text) {
  try { return JSON.parse(text); } catch { return text; }
}

module.exports = { launch, chrome, reply, text, failed, DEFAULTS, ORIGIN, DROP };
