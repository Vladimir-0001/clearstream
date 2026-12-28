// The phone Downloads row in a real browser (round-2 audit: at 390 px, Play, "Resume seeding" and the trash
// icon took the row and crushed titles to about 50 px). Renders the real buildTorrentRow/updateTorrentRow with
// the real stylesheets in headless Chromium and measures. Headless windows are at least 500 px wide, so the
// phone is a 390 px-wide page inside a narrow viewport. Skipped when no Chromium is installed.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { dumpDom } = require('./dump_dom.cjs');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const between = (from, to) => source.slice(source.indexOf(from), source.indexOf(to, source.indexOf(from)));
// Day 47 (docs/FRONTEND-PERFORMANCE.md "Day 47: lazy Downloads"): Downloads' rows are downloads.js's (beside the app.js
// it is given; the code before that change has them in app.js itself, where setText/setAttr sit inside the rows' slice).
const DL_PATH = ('app/static/app.js').replace(/app\.js$/, 'downloads.js');
const LAZY = fs.existsSync(DL_PATH);
const DL = LAZY ? fs.readFileSync(DL_PATH, 'utf8') : source;
const dlBetween = (from, to) => { const at = DL.indexOf(from), end = DL.indexOf(to, at);
  if (at < 0 || end <= at) throw new Error(`downloads.js has ${from} … ${to}`); return DL.slice(at, end); };
const ROWS = dlBetween('// Rows are keyed by hash and updated in place', 'function playDownload(')
  + (LAZY ? between('// Writes only what changed', '// Day 30: the administrator') : '');
const CHROME = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find(p => p && fs.existsSync(p));

function measure(width) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-dl-layout-'));
  const css = ['base.css', 'styles.css'].map(f => `<link rel="stylesheet" href="${path.resolve('app/static', f)}">`).join('');
  const script = `
    const state = { admin: true };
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
    const base = { name: 'Nosferatu.1922.1080p.BluRay.x264-GRP', title: 'Nosferatu (1922)', state: 'pausedUP', progress: 1,
      size: 3e9, dlspeed: 0, eta: null, ratio: 0.4, num_seeds: 3, num_leechs: 1, paused: true, added_by: 'rowan',
      can_manage: true, media_id: 7, files: 1 };
    const list = $('#torrent-list');
    renderTorrents(list, [{ ...base, hash: 'a'.repeat(40) }, { ...base, hash: 'b'.repeat(40), state: 'downloading',
      progress: 0.4, paused: false, media_id: null, files: 0 }]);
    const out = $$('.torrent', list).map(row => ({ card: row.getBoundingClientRect().width,
      title: $('.torrent-title', row).getBoundingClientRect().width,
      name: $('.torrent-name', row).getBoundingClientRect().width,
      actionsBelow: $('.torrent-actions', row).getBoundingClientRect().top >= $('.torrent-title', row).getBoundingClientRect().bottom - 1,
      overflow: row.scrollWidth > row.clientWidth + 1, iconOnly: row.dataset.iconActions === 'true' }));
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

// Day 20 (U20-7, docs/BRAND.md "Day 20: feels bought, not built"): a row whose actions are only icons (pause, remove)
// keeps them beside the title; their own row left the active card half empty. Play or Open in Library still wrap.
test('at 390 px the title gets at least 60% of the card; text actions sit on their own row, icons beside it', { skip: !CHROME && 'no Chromium' }, () => {
  const rows = measure(390);
  assert.deepEqual(rows.map((r) => r.iconOnly), [true, false], 'a downloading row with icons first, then a finished one with Play');
  for (const row of rows) {
    assert.ok(row.title >= 0.6 * row.card, `title ${row.title}px of a ${row.card}px card`);
    assert.equal(row.actionsBelow, !row.iconOnly, row.iconOnly ? 'icons beside the title' : 'actions are below the title');
    assert.ok(row.card <= 358 && !row.overflow, 'the card fits the 390 px screen with its 16 px gutters');
  }
});

test('at 1440 px the actions stay beside the title', { skip: !CHROME && 'no Chromium' }, () => {
  for (const row of measure(1440)) {
    assert.ok(!row.actionsBelow, 'one line on a desktop');
  }
});
