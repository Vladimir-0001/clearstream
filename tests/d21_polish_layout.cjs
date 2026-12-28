'use strict';
// Day 21 (U21-8; docs/BRAND.md "Day 21: feels bought, round 2"): on a phone a finished Downloads row was three lines
// tall for two lines of words: the title, then Play and remove on a row of their own, then "In your library". Play and
// remove now sit on the status line. Renders the real buildTorrentRow/updateTorrentRow with the real stylesheets in
// headless Chromium (tests/downloads_layout.cjs's page) and measures. Skipped when no Chromium is installed.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d21_polish_layout.cjs
// D21L_CSS / D21L_APP: another styles.css / app.js to measure (the code before this change, to see it fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { dumpDom } = require('./dump_dom.cjs');

const source = fs.readFileSync(process.env.D21L_APP || 'app/static/app.js', 'utf8');
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows are downloads.js's (beside the app.js
// it is given; the code before that change has them in app.js itself, where setText/setAttr sit inside the rows' slice).
const DL_PATH = (process.env.D21L_APP || 'app/static/app.js').replace(/app\.js$/, 'downloads.js');
const LAZY = fs.existsSync(DL_PATH);
const DL = LAZY ? fs.readFileSync(DL_PATH, 'utf8') : source;
const dlBetween = (from, to) => { const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`); return DL.slice(at, end); };
const ROWS = dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
  + (LAZY ? between('// Writes only what changed', '// Day 30: the administrator') : '');
const CHROME = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1248/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find((p) => p && fs.existsSync(p));

function measure(width) {
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'cs-d21-layout-'));
  const sheets = [path.resolve('app/static/base.css'), path.resolve(process.env.D21L_CSS || 'app/static/styles.css')];
  const css = sheets.map((f) => `<link rel="stylesheet" href="${f}">`).join('');
  const script = `
    const state = { admin: false };
    const h = (tag, props, ...children) => { const el = document.createElement(tag);
      for (const [k, v] of Object.entries(props || {})) {
        if (k === 'class') el.className = v; else if (k === 'dataset') Object.assign(el.dataset, v);
        else if (k === 'hidden') el.hidden = !!v; else if (v !== null && v !== undefined) el.setAttribute(k, v); }
      el.append(...children.flat().filter(c => c !== null && c !== undefined && c !== false)); return el; };
    const icon = () => h('span', { class: 'icon', style: 'display:inline-block;width:18px;height:18px' });
    const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
    ${between('function fmtBytes(', 'function hueFor(')}
    ${dlBetween('const STATE_LABEL = {', LAZY ? '// Day 21 (PT-71' : 'async function loadDownloads(')}
    ${ROWS}
    const base = { name: 'Nosferatu.1922.1080p.BluRay.x264-GRP', title: 'Nosferatu (1922)', state: 'stalledUP', progress: 1,
      size: 3e9, dlspeed: 0, eta: null, ratio: 0.4, num_seeds: 3, num_leechs: 1, paused: false, added_by: 'you',
      can_manage: true, media_id: 7, files: 1 };
    const list = $('#torrent-list');
    renderTorrents(list, [{ ...base, hash: 'a'.repeat(40) }, { ...base, hash: 'b'.repeat(40), title: 'The Matrix (1999)' }]);
    const box = (el) => el.getBoundingClientRect();
    const out = $$('.torrent', list).map(row => ({ card: box(row).width, height: box(row).height,
      title: box($('.torrent-title', row)), actions: box($('.torrent-actions', row)), meta: box($('.torrent-meta', row)),
      overflow: row.scrollWidth > row.clientWidth + 1 }));
    document.title = 'RESULT' + JSON.stringify(out);`;
  const html = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">${css}</head>
    <body><main class="page" style="box-sizing:border-box;width:${width}px;padding:0 16px"><ul id="torrent-list" class="torrent-list"></ul></main><script>${script}</script></body></html>`;
  const file = path.join(dir, 'page.html');
  fs.writeFileSync(file, html);
  try {
    const dom = dumpDom(CHROME, `file://${file}`, { args: [`--window-size=${width},900`, '--allow-file-access-from-files'], budget: 3000 });
    const found = /<title>RESULT(.*?)<\/title>/s.exec(dom);
    assert.ok(found, 'the page rendered and measured');
    return JSON.parse(found[1].replace(/&quot;/g, '"').replace(/&amp;/g, '&'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test('at 390 px a finished row\'s Play and remove sit on its status line, under the title', { skip: !CHROME && 'no Chromium' }, () => {
  for (const row of measure(390)) {
    // Before: 139 px (title, then Play and remove at 44-88, then "In your library" at 100-122); now 115 px.
    assert.ok(row.height <= 120, `two lines, not three: ${Math.round(row.height)} px`);
    assert.ok(row.actions.top >= row.title.bottom - 1, 'below the title, which keeps the full width');
    assert.ok(row.actions.top < row.meta.bottom && row.actions.bottom > row.meta.top,
      `on the "In your library" line (actions ${Math.round(row.actions.top)}–${Math.round(row.actions.bottom)}, status ${Math.round(row.meta.top)}–${Math.round(row.meta.bottom)})`);
    assert.ok(row.actions.left >= row.meta.right - 1, 'beside it, on the right');
    assert.ok(row.card <= 358 && !row.overflow, 'fits the 390 px screen with its 16 px gutters');
  }
});

// #207: iOS 18.4 gives every <button> align-items:flex-start, desktop browsers (WebKit included) don't. A card is a
// column button, so its poster got no width there and, by its aspect-ratio, no height. No desktop browser shows that by
// itself, so the page below starts with the phone's default at zero weight: any rule of ours still wins over it.
test('a card keeps its poster under the iPhone\'s own button default', { skip: !CHROME && 'no Chromium' }, () => {
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'cs-207-'));
  const sheets = [path.resolve('app/static/base.css'), path.resolve(process.env.D21L_CSS || 'app/static/styles.css')];
  const card = (cls) => `<button class="card ${cls}" type="button"><div class="poster"><div class="poster-fallback"></div></div>
    <div class="card-body"><span class="card-title">Spring</span><span class="card-meta"><span>2019</span></span></div></button>`;
  const file = path.join(dir, 'page.html');
  fs.writeFileSync(file, `<!doctype html><html><head><meta charset="utf-8"><style>:where(button){align-items:flex-start}</style>
    ${sheets.map((f) => `<link rel="stylesheet" href="${f}">`).join('')}</head><body><main class="page">
    <div class="grid">${card('has-tint')}${card('card-wide')}${card('collection-film')}</div>
    <div class="search-group"><div class="grid">${card('lone')}</div></div>
    <button class="continuity-surface card resume" type="button">Resume</button></main><script>
    const align = (s) => getComputedStyle(document.querySelector(s)).alignItems;
    document.title = 'RESULT' + JSON.stringify({ lone: align('.lone'), resume: align('.resume'),
      posters: [...document.querySelectorAll('.poster')].map((p) => [p.offsetWidth, p.offsetHeight]) });
    </script></body></html>`);
  try {
    const dom = dumpDom(CHROME, `file://${file}`, { args: ['--window-size=600,900', '--allow-file-access-from-files'], budget: 3000 });
    const out = JSON.parse(/<title>RESULT(.*?)<\/title>/s.exec(dom)[1].replace(/&quot;/g, '"'));
    assert.equal(out.posters.length, 4);
    for (const [w, h] of out.posters) assert.ok(w > 60 && h > 60, `every poster has a size: ${JSON.stringify(out.posters)}`);
    assert.deepEqual([out.lone, out.resume], ['center', 'center'], 'the lone search result and the resume card keep their own');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('the card rule says how its children line up, for iPhones (runs without a browser)', () => {
  const css = fs.readFileSync(process.env.D21L_CSS || 'app/static/styles.css', 'utf8').replace(/\/\*[\s\S]*?\*\//g, '');
  assert.match(/(?:^|\})\s*\.card\s*\{([^}]*)\}/m.exec(css)[1], /align-items:\s*stretch/);
});

test('at 1440 px the row is as before: actions beside the title', { skip: !CHROME && 'no Chromium' }, () => {
  for (const row of measure(1440)) assert.ok(row.actions.top < row.title.bottom, 'one line on a desktop');
});
