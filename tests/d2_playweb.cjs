// Day 2, play-web (docs/PLAY-NOW.md "Day 2: user-team fixes"): the user team's findings on the web player and Play,
// each replayed on the real code. Run: node --test tests/d2_playweb.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// F1  Play never cancels the copy that won (it finished before its opening was "ready");
// F3  a title with nothing to fetch says so on its main action instead of offering Get & play;
// F5  the rights question fits a 390 px phone (real stylesheets in headless Chromium; skipped without one);
// F6  a start whose stream can't be loaded ends on an error card (library file) or says it is stuck (downloading);
// 5   no "is ready to watch" toast while the player is opening;
// 6   a web release reads "Web release", never "Streaming".
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { execFileSync } = require('node:child_process');
const { clockLimit } = require('./virtual_clock.js');
const { timerSorter, UNUSED_TIMERS } = require('./player_harness.js'); // day 8: retries are retries

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => {
  const at = source.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  return source.slice(at, source.indexOf(to, at));
};
const MB = 1024 * 1024;

// ---------- F1: pressPlay's copies when the file lands in the library (the harness of tests/press_play.cjs)

const hashOf = (url) => ({ 'tok-A': 'a', 'tok-B': 'b' }[url] ?? 'f').repeat(40);
const release = (n) => ({ title: `The.Matrix.1999.1080p.BrRip.x264-${n}`, provider: 'catalog_index', torrent_url: `tok-${n}`, availability: { level: 'good' }, member_label: 'Full HD 1080p' });
const choices = (...ns) => ({ complete: true, sources: 1, errors: [], choices: ns.map((n, i) => ({ recommended: i === 0, release: release(n), alternates: [] })) });

function press({ releases, server }) {
  let clock = 0;
  const later = clockLimit();
  const calls = [], played = [];
  const node = (tag = 'div', props = {}, ...children) => ({ tag, props, children, textContent: '', hidden: !!props?.hidden, handlers: {},
    classList: { add() {}, remove() {} }, replaceChildren(...c) { this.children = c; }, addEventListener(k, fn) { this.handlers[k] = fn; } });
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const sheet = { key: 'movie/tt0133093', title: { kind: 'movie', id: 'tt0133093', title: 'The Matrix', episodes: [] }, avail: { local: [], downloads: [] }, tracked: new Set() };
  const context = vm.createContext({
    URLSearchParams, URL, console: { warn() {} }, navigator: {}, state: { username: 'ana', admin: false, sheet }, responses: new Map(),
    Date: { now: () => clock }, setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    fmtSpeed: (n) => `${Math.round(n / 1024)} KB/s`, releaseUrl: () => '/api/entertainment/releases/movie/tt0133093?',
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    localStorage: { getItem: () => '1', setItem() {} }, toast() {}, presentPlayer: (d) => d.showModal(),
    h: node, icon: () => node(), $: (sel) => nodes[sel] ?? null, stopCardPreview() {}, epShort: () => '',
    greedyWanted: () => false, ensureHls: () => Promise.resolve({}),
    localFor: (avail) => avail?.local?.[0] ?? null, downloadFor: (avail) => avail?.downloads.find((d) => d.phase !== 'ready') ?? null,
    openPlayer: (item) => { played.push([clock, item.id]); },
    api: async (path, opts = {}) => {
      calls.push(`${opts.method ?? 'GET'} ${path}${opts.json?.torrent_url ? ` ${opts.json.torrent_url}` : ''}`);
      if (path.includes('/releases/')) return releases;
      if (path === '/api/torrents/from-result') return { info_hash: hashOf(opts.json.torrent_url), joined: false };
      return null;
    },
    refreshAvailability: async (s) => {
      clock += 50;
      s.avail = { local: [], downloads: [], ...server({ clock, calls }) };
    },
  });
  vm.runInContext(between('// ---------- press play ----------', '\nfunction renderTitle('), context);
  return { calls, played, start: () => context.pressPlay(sheet, null, null) };
}
const cancels = (calls) => calls.filter((c) => c.endsWith('/cancel'));
const library = { media: { id: 78536, size: 1900 * MB }, position: 0, season: null, episodes: [] };

test('F1. a copy that finishes before its opening is "ready" is played from the library, never cancelled', async () => {
  // The user team's Matrix: a fast copy finished (phase "ready", the file imported) on the same answer the library
  // copy appeared in. Play used to send POST /cancel for it; the server refused with 409.
  const a = 'a'.repeat(40);
  const t = press({ releases: choices('A'), server: ({ clock }) => clock < 5000
    ? { downloads: [{ hash: a, phase: 'downloading', progress: 0.4, dlspeed: 30 * MB, stream: { media: { id: 9 }, fraction: 0.004, ready: false }, wait: { stage: 'downloading', connected: true, age: 4 } }] }
    : { local: [library], downloads: [{ hash: a, phase: 'ready', progress: 1, dlspeed: 0, stream: null, wait: { stage: 'done', age: 5 } }] } });
  await t.start();
  assert.deepEqual(t.played.map(([, id]) => id), [78536]);
  assert.deepEqual(cancels(t.calls), [], 'the winner is never cancelled');
});

test('F1. with two copies racing, only the one still coming is cancelled when the other finishes', async () => {
  // Copy A crawls (40 KB/s), so copy B starts alongside it at 45 s; B finishes and lands in the library.
  const a = 'a'.repeat(40), b = 'b'.repeat(40);
  const t = press({ releases: choices('A', 'B'), server: ({ clock, calls }) => {
    const slow = { hash: a, phase: 'downloading', progress: 0.001, dlspeed: 40 * 1024, stream: { media: { id: 9 }, fraction: 0.001, ready: false }, wait: { stage: 'downloading', connected: true, age: Math.round(clock / 1000) } };
    if (!calls.some((c) => c.endsWith('tok-B'))) return { downloads: [slow] };
    const bAt = clock - 46000;
    return bAt < 8000
      ? { downloads: [slow, { hash: b, phase: 'downloading', progress: 0.5, dlspeed: 30 * MB, stream: { media: { id: 10 }, fraction: 0.004, ready: false }, wait: { stage: 'downloading', connected: true, age: 1 } }] }
      : { local: [library], downloads: [slow, { hash: b, phase: 'ready', progress: 1, dlspeed: 0, stream: null, wait: { stage: 'done', age: 8 } }] };
  } });
  await t.start();
  assert.deepEqual(t.played.map(([, id]) => id), [78536]);
  assert.deepEqual(cancels(t.calls), [`POST /api/torrents/${a}/cancel`], 'the loser only');
});

// ---------- F3: what the sheet's main action offers when the lookup found nothing to fetch

function words() {
  const ctx = vm.createContext({});
  vm.runInContext(`${between('function startCost(', 'async function releaseChoices(')}\n${between('const GET_WAIT', '// A release in a member')}
    ${between('const SOURCE_WORDS', 'function fileQuality(')}
    Object.assign(this, { playCandidates, getUnavailable: typeof getUnavailable === 'function' ? getUnavailable : () => null, getWait, memberLabel });`, ctx);
  return ctx;
}

test('F3. a finished lookup with nothing Play would fetch: the main action says "Not available right now"', () => {
  const { getUnavailable, getWait } = words();
  // Buddy (tt0118787): every copy unshared. The hint said "Not available to download right now" under Get & play.
  const buddy = { complete: true, sources: 2, errors: [], choices: [{ recommended: true, release: { title: 'Buddy.1997', torrent_url: 'x', availability: { level: 'none' } }, alternates: [] }] };
  assert.equal(getWait(buddy), 'Not available to download right now.');
  // Day 3 (client review): its copies are still listed under Choose a version, so the hint no longer says "none".
  assert.deepEqual({ ...getUnavailable(buddy) }, { label: 'Not available right now', hint: 'No copy Get & play would pick right now. Choose a version to see what your sources list.', listed: true });
  assert.deepEqual({ ...getUnavailable({ complete: true, sources: 1, errors: [], choices: [] }) }, { label: 'Not available right now', hint: 'None of your sources has a copy right now.' });
  // An episode only inside a season pack: the chooser has it, Play doesn't.
  assert.equal(getUnavailable({ complete: true, sources: 1, errors: [], choices: [], packs: [{}] }).choose, true);
  // Unsure, or something to fetch: Get & play stays.
  assert.equal(getUnavailable(undefined), null, 'not looked up yet');
  assert.equal(getUnavailable({ complete: false, sources: 1, choices: [] }), null, 'still looking');
  assert.equal(getUnavailable({ complete: true, sources: 2, errors: ['timeout'], choices: [] }), null, 'a source failed: Play asks again');
  assert.equal(getUnavailable(choices('A')), null);
});

test('F3. the sheet checks for that before it offers Get & play, and offers Check again', () => {
  const primary = between('const renderPrimary = (', '// A damaged copy says so'); // takes `refocus` since review-fix
  // Day 20 (U20-5): the label is `${coming ? "Play" : "Get & play"}${label…}` (Play for a download already under way).
  const none = primary.indexOf('getUnavailable('), get = primary.indexOf('"Get & play"}${label');
  assert.ok(none > 0 && none < get, 'the unavailable branch comes first');
  assert.match(primary, /disabled: !none\.choose \}, none\.label/); // round 11: one button, disabled unless it chooses
  assert.match(primary, /"Check again"/);
  assert.match(primary, /responses\.delete\(releaseUrl\(title, target\)\)/, 'Check again asks afresh, not the 5-minute answer');
  // The lookup the sheet starts on opening re-renders the button when it finds nothing, while that button is shown
  // (day 17, U17-1: a replaced button's answer returns first; tests/d17_web.cjs covers both orders).
  // Round 11 area 11: the button stays, so "replaced" is "drawn again since" (`drawn`).
  assert.match(primary, /if \(primaryFrom !== drawn\) \{[\s\S]*?return;\s*\}\s*if \(getUnavailable\(data\)\) return renderPrimary\(\);/);
});

// ---------- 6: release source labels

test('6. a web release reads "Web release" where viewers see it, never "Streaming"', () => {
  const { memberLabel } = words();
  for (const src of ['webdl', 'webrip', 'web']) assert.equal(memberLabel({ tier_label: 'Full HD 1080p', quality: { source: src } }), 'Full HD 1080p · Web release');
  assert.equal(memberLabel({ tier_label: '4K Ultra HD', quality: { source: 'remux' } }), '4K Ultra HD · Blu-ray');
});

// ---------- 5: the "ready to watch" toast

function refresher(playerOpen) {
  const toasts = [];
  const sheet = { title: { kind: 'movie', id: 'tt0133093', title: 'The Matrix' }, tracked: new Set(['a'.repeat(40)]), listeners: new Set(),
    avail: { local: [], downloads: [{ hash: 'a'.repeat(40), phase: 'downloading' }] } };
  const ctx = vm.createContext({
    URLSearchParams, AbortController, state: { sheet }, toast: (text) => toasts.push(text), refreshStatus() {}, loadFollowStatus() {},
    $: (sel) => (sel === '#player-dialog' ? { open: playerOpen } : { hidden: true }), hevcParam: () => '',
    setTimeout: () => 0, clearTimeout() {}, document: { hidden: false },
    api: async () => ({ local: [library], downloads: [{ hash: 'a'.repeat(40), phase: 'ready' }] }),
  });
  vm.runInContext(between('async function refreshAvailability(', 'function localFor('), ctx);
  return { toasts, run: () => ctx.refreshAvailability(sheet, { quiet: true }) };
}

test('5. no "is ready to watch" toast while the player is open (Play is opening it); the sheet alone still gets it', async () => {
  const opening = refresher(true);
  await opening.run();
  assert.deepEqual(opening.toasts, [], 'the player says "Preparing playback…" itself');
  const sheetOnly = refresher(false);
  await sheetOnly.run();
  assert.deepEqual(sheetOnly.toasts, ['“The Matrix” is ready to watch.']);
});

// ---------- F6: a start whose stream can't be loaded (the real openPlayer, the harness of tests/d2_handoff.cjs)

function player({ downloading = null, playlist }) {
  const elements = [], nodes = new Map(), requests = [], retries = [];
  class Element {
    constructor(tag, attrs = {}) {
      this.tag = tag; this.attrs = { ...attrs }; this.listeners = new Map();
      this.paused = true; this.currentTime = 0; this.duration = NaN; this.readyState = 0;
      this.seekable = this.buffered = { length: 0 };
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      this.style = { setProperty() {} };
      Object.assign(this, attrs); elements.push(this);
    }
    addEventListener(name, fn) { this.listeners.set(name, [...(this.listeners.get(name) || []), fn]); }
    removeEventListener(name, fn) { this.listeners.set(name, (this.listeners.get(name) || []).filter((f) => f !== fn)); }
    setAttribute(name, value) { this.attrs[name] = value; }
    getAttribute(name) { return this.attrs[name] ?? null; }
    removeAttribute(name) { delete this.attrs[name]; }
    set src(value) { this.attrs.src = value; }
    get src() { return this.attrs.src || ''; }
    replaceChildren(...kids) { this.shown = kids; }
    get children() { return (this.shown ?? this.kids ?? []).filter(child => child instanceof Element); }
    get lastChild() { return this.kids?.at(-1); }
    append(...kids) { this.appended = [...(this.appended || []), ...kids]; }
    appendChild() {}
    showModal() { this.open = true; }
    close() { this.open = false; }
    canPlayType(type) { return type.includes('mpegurl') ? 'probably' : ''; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    load() { this.currentTime = 0; }
    focus() {}
  }
  const $ = (selector) => {
    if (!nodes.has(selector)) nodes.set(selector, new Element('div'));
    return nodes.get(selector);
  };
  const document = { hidden: false, createElement: (tag) => new Element(tag), addEventListener() {}, removeEventListener() {} };
  class Hls {
    static isSupported() { return true; }
    on() {} loadSource() {} attachMedia() {} stopLoad() {} startLoad() {} recoverMediaError() {} destroy() {}
  }
  Hls.Events = {}; Hls.ErrorTypes = {}; Hls.DefaultConfig = { loader: class {} };
  const window = { MediaMetadata: class {}, Hls, addEventListener() {}, removeEventListener() {} };
  const storage = new Map();
  const info = { mode: 'remux', duration: 5657.12, audio: [{ codec: 'aac', channels: 6 }], convertible: true, downloading };
  const api = (path, options = {}) => {
    if (path.split('?')[0].endsWith('/playback-info')) return Promise.resolve(info);
    if (path === '/api/playback/1') return Promise.resolve(options.method === 'PUT' ? null : { position: 0, duration: 0, updated_at: 0, server_time: Date.now() / 1000 });
    if (path.startsWith('/api/media/1/hls?')) return new Promise((resolve) => requests.push({ path, resolve }));
    return Promise.resolve(null);
  };
  const ctx = vm.createContext({
    state: { player: null, username: 'viewer' }, $, api, document, window, Date, AbortController,
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v), removeItem: (k) => storage.delete(k) },
    h: (tag, attrs, ...kids) => Object.assign(new Element(tag, attrs), { kids: kids.flat() }),
    navigator: { vendor: 'Google Inc.', userAgent: 'Chrome test' }, Image: class { addEventListener() {} },
    icon: () => new Element('svg'), toast() {}, stopCardPreview() {}, presentPlayer: (dialog) => dialog.showModal(), autoPip: () => false, takeWarmStart: () => null,
    greedyWanted: () => false, greedyPref: (key, fallback) => storage.get(key) ?? fallback, greedyPrefSet: (key, value) => storage.set(key, value),
    greedyKeys: { worked: 'w', failures: 'f', failed: 'x', noAltSource: 'n' },
    ensureHls: () => Promise.resolve(Hls), greedyFeed: () => ({}), greedyName: () => 'n', greedyLoader: () => class {},
    handoffLoader: () => class {}, GREEDY_BUFFER: {}, GREEDY_DEEP_BUFFER: {}, greedyForget() {}, canSaveFiles: () => true,
    fmtClock: String, setInterval: () => 0, clearInterval() {},
    setTimeout: timerSorter({ retries, named: UNUSED_TIMERS }).setTimeout,
    clearTimeout() {},
    fetch: async (url) => ({ ...playlist(url), text: async () => '#EXTM3U\n' }),
  });
  ctx.showOverlay = () => {};
  vm.runInContext(between('const languageNames = ', '// ---------- home ----------'), ctx);
  vm.runInContext(between('function trickplayTile(', 'function presentPlayer('), ctx);
  vm.runInContext(between('async function openPlayer(', '\n$("#reindex-library")'), ctx);
  const flush = async () => { for (let i = 0; i < 5; i++) await new Promise(setImmediate); };
  const text = (n) => (typeof n === 'string' ? n : [...(n?.kids ?? [])].map(text).join(''));
  const alert = () => elements.find((e) => e.attrs?.role === 'alert');
  return {
    requests, alert,
    note: () => ($('#player-note').shown ?? []).map(text).join(''),
    card: () => alert() && { title: text(alert().kids.find((k) => k.tag === 'h3')), text: text(alert().kids.find((k) => k.tag === 'p')),
      buttons: alert().kids.find((k) => k.attrs?.class === 'player-error-actions').kids.filter(Boolean).map(text) },
    open: async () => { ctx.openPlayer({ id: 1, title: 'Sandbox HEVC Film', kind: 'video', mtime: 1 }, null, null, {}); await flush(); },
    // Answer every session asked for, then run what is waiting (each playlist ask's 1 s pause, a recover's wait).
    step: async () => {
      for (const r of requests) if (!r.answered) { r.answered = true; r.resolve({ session: `s${requests.indexOf(r)}`, playlist: `/api/media/hls/s${requests.indexOf(r)}/index.m3u8`, start: 0, timeline: 'event' }); }
      await flush();
      const now = retries.splice(0);
      for (const fn of now) fn();
      await flush();
      return now.length;
    },
  };
}
// The user team's blocked /hls/: every playlist fetch fails at the network level (net::ERR_FAILED).
const blocked = () => { throw new TypeError('Failed to fetch'); };

test('F6. a library file whose playlist can never be loaded ends on an error card with Try again (was: retried for ever)', async () => {
  const t = player({ playlist: blocked });
  await t.open();
  let asks = 0;
  for (; asks < 200 && !t.alert(); asks++) if (!(await t.step())) break;
  assert.ok(t.alert(), `no error card after ${asks} steps and ${t.requests.length} sessions; the note said “${t.note()}”`);
  assert.deepEqual(t.card(), { title: 'Couldn’t start playing',
    text: 'This device couldn’t load the stream from your library. Check your connection (a VPN or a content filter can block it), then try again.',
    buttons: ['Try again', 'Close'] });
  assert.equal(t.requests.length, 3, 'three starts in all, the same mode each time');
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), 'converting can’t fix an unreachable stream');
  assert.ok(asks <= 35, `${asks} asks about 1 s apart (the user team watched 19 and more)`);
});

test('F6. a still-downloading file keeps trying (the day-2 rule) and says it is stuck, with the reason', async () => {
  const t = player({ downloading: { playable_seconds: 600, fraction: 0.1 }, playlist: blocked });
  await t.open();
  for (let i = 0; i < 80; i++) await t.step();
  assert.equal(t.alert(), undefined, 'no dead end while the download is still coming');
  assert.ok(t.requests.length >= 5, `${t.requests.length} starts`);
  assert.match(t.note(), /^Stuck: this device can’t load the stream from your library \(\d+ tries\)\. Still trying…$/);
});

test('F6. a playlist that is only slow to come (503 while the encoder starts) is not called unreachable', async () => {
  let asked = 0;
  const t = player({ playlist: () => (++asked < 25 ? { ok: false, status: 503 } : { ok: true, status: 200 }) });
  await t.open();
  for (let i = 0; i < 40; i++) await t.step();
  assert.equal(t.alert(), undefined);
  assert.equal(t.requests.length, 1, 'one session, waited on');
});

// ---------- F5: the rights question on a 390 px phone (the real dialog and stylesheets in headless Chromium)

const CHROME = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find((p) => p && fs.existsSync(p));

function measureRights() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-rights-'));
  const css = ['base.css', 'styles.css'].map((f) => `<link rel="stylesheet" href="${path.resolve('app/static', f)}">`).join('');
  // base.css names /static/fonts/…, which a file:// page can't reach: the same Inter, by its path here.
  const font = `<style>@font-face { font-family: "Inter"; src: url("${path.resolve('app/static/fonts/InterVariable.woff2')}") format("woff2"); font-weight: 100 900; }</style>`;
  const script = `
    const state = { username: 'ana' };
    const h = (tag, props, ...children) => { const el = document.createElement(tag);
      for (const [k, v] of Object.entries(props || {})) {
        if (k === 'class') el.className = v; else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
        else if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v === true ? '' : v); }
      el.append(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false)); return el; };
    const setReadyAhead = () => Promise.resolve();
    ${between('const rightsKey = () =>', 'function setReadyAhead(')}
    ${between('function rightsAcknowledged(', 'function rightsRemembered(')}
    rightsAcknowledged({ label: 'Full HD 1080p · 1.9 GB', other() {} });
    document.fonts.ready.then(() => {
      const dialog = document.querySelector('dialog.modal');
      document.getAnimations().forEach(a => a.finish()); // dialog[open]'s entrance scales it
      const box = dialog.getBoundingClientRect(), inner = box.right - parseFloat(getComputedStyle(dialog).borderRightWidth);
      const form = dialog.querySelector('form');
      const out = { dialog: Math.round(box.width), formScroll: form.scrollWidth, formClient: form.clientWidth,
        dialogScroll: dialog.scrollWidth, dialogClient: dialog.clientWidth,
        past: [...form.querySelectorAll('button, p, label, h2')].map(el => ({ text: el.textContent.slice(0, 30), over: Math.round(el.getBoundingClientRect().right - inner) }))
          .filter(x => x.over > 0) };
      parent.postMessage('RESULT' + JSON.stringify(out), '*');
    });`;
  const html = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">${css}${font}</head>
    <body><script>${script}</script></body></html>`;
  // Headless windows are at least 500 px wide: the phone is a 390 px frame, whose own viewport sizes the dialog
  // (min(480px, 100vw - 32px), and the browser's max-width of 100% - 2em - 6px) and matches the phone media queries.
  fs.writeFileSync(path.join(dir, 'phone.html'), html);
  const file = path.join(dir, 'page.html');
  fs.writeFileSync(file, `<!doctype html><html><body style="margin:0"><iframe src="phone.html" width="390" height="844" style="border:0"></iframe>
    <script>addEventListener('message', (e) => { document.title = e.data; });</script></body></html>`);
  try {
    const dom = execFileSync(CHROME, ['--headless=new', '--no-sandbox', '--disable-gpu', '--window-size=390,844',
      '--allow-file-access-from-files', '--virtual-time-budget=5000', '--dump-dom', `file://${file}`],
    { encoding: 'utf8', timeout: 60000, stdio: ['ignore', 'pipe', 'ignore'] });
    const found = /<title>RESULT(.*?)<\/title>/s.exec(dom);
    assert.ok(found, 'the page rendered and measured');
    return JSON.parse(found[1].replace(/&quot;/g, '"').replace(/&amp;/g, '&'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test('F5. the rights question fits its box on a 390 px phone: nothing past its right edge', { skip: !CHROME && 'no Chromium' }, () => {
  const m = measureRights();
  assert.ok(m.dialog <= 358, `the dialog is ${m.dialog} px wide`);
  assert.deepEqual(m.past, [], `past the dialog's right edge: ${JSON.stringify(m.past)}`);
  assert.ok(m.formScroll <= m.formClient && m.dialogScroll <= m.dialogClient, JSON.stringify(m));
});


test('automatic play never takes a manual-only copy, even as a fallback', () => {
  const { playCandidates, getUnavailable } = words();
  const data = choices('A');
  const c = data.choices[0];
  c.release.manual_only = 'Polish audio';
  c.alternates = [{ ...release('B'), manual_only: 'Subtitles can’t be turned off' }];
  assert.equal(playCandidates(data).length, 0);
  assert.equal(getUnavailable(data).listed, true);
  const plain = release('C');
  c.alternates.push(plain);
  assert.equal(playCandidates(data)[0], plain);
  assert.equal(playCandidates(data, new Set([plain.title])).length, 0);
});
