'use strict';
// Day 28, the UI pass (docs/UI.md "Day 28: the UI pass"): on a phone a title page's buttons were two equal rows
// ("Get & play" beside "My List", then "Trailer" alone at full width, or Play/My List over Follow/Trailer for a show).
// Now the one thing to press is wide and alone, and the rest share one row under it. A title with nothing on the NAS
// shows "Choose a version" under its heading, not centred in the column. Measured with the real stylesheets in
// headless Chromium (tests/d21_polish_layout.cjs's way). Skipped when no Chromium is installed.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d28_ui_layout.cjs
// D28L_CSS: another styles.css to measure (the code before this change, to see it fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const CHROME = [process.env.CHROME, path.join(os.homedir(), '.cache/ms-playwright/chromium-1248/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1208/chrome-linux64/chrome'),
  path.join(os.homedir(), '.cache/ms-playwright/chromium-1181/chrome-linux/chrome'), '/usr/bin/chromium', '/usr/bin/google-chrome']
  .find((p) => p && fs.existsSync(p));

function measure(width, buttons, small = []) {
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'cs-d28-layout-'));
  const sheets = [path.resolve('app/static/base.css'), path.resolve(process.env.D28L_CSS || 'app/static/styles.css')];
  const css = sheets.map((f) => `<link rel="stylesheet" href="${f}">`).join('');
  const icon = '<svg class="icon" width="18" height="18" aria-hidden="true"></svg>';
  // The title sheet's markup as openTitle draws it: primarySlot (display: contents) holds the primary button.
  const actions = `<span class="primary-slot"><button class="btn btn-primary" type="button">${icon}${buttons[0]}</button>`
    + small.map((b) => `<button class="btn btn-secondary btn-sm" type="button">${b}</button>`).join('') + '</span>'
    + buttons.slice(1).map((b) => `<button class="btn btn-secondary" type="button">${icon}${b}</button>`).join('');
  const script = `
    const box = (el) => { const r = el.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, width: r.width }; };
    const row = document.querySelector('.hero-actions');
    const out = { row: box(row), buttons: [...row.querySelectorAll('.btn')].map(box),
      spill: [...row.querySelectorAll('.btn')].filter((b) => b.scrollWidth > b.clientWidth + 1).map((b) => b.textContent),
      aside: box(document.querySelector('.aside-block')), choose: box(document.querySelector('.aside-block .btn')),
      headingShown: getComputedStyle(document.querySelector('.aside-block h3')).display !== 'none' };
    const words = document.createRange(); words.selectNodeContents(document.querySelector('.aside-block .btn').firstChild);
    out.words = box(words);
    document.title = 'RESULT' + JSON.stringify(out);`;
  const html = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">${css}</head>
    <body style="margin:0"><dialog id="title-dialog" open style="position:static;width:${width}px;max-width:none;margin:0;border:0;padding:0 20px;box-sizing:border-box">
    <div class="title-headline"><div class="hero-actions">${actions}</div></div>
    <div class="aside-block"><h3>Availability</h3><button class="btn btn-quiet btn-sm" type="button">Choose a version${icon}</button></div>
    </dialog><script>${script}</script></body></html>`;
  const file = path.join(dir, 'page.html');
  fs.writeFileSync(file, html);
  try {
    const dom = execFileSync(CHROME, ['--headless=new', '--no-sandbox', '--disable-gpu', `--window-size=${width},900`, `--user-data-dir=${dir}/profile`,
      '--allow-file-access-from-files', '--virtual-time-budget=3000', '--dump-dom', `file://${file}`],
    { encoding: 'utf8', timeout: 60000, stdio: ['ignore', 'pipe', 'ignore'] });
    const found = /<title>RESULT(.*?)<\/title>/s.exec(dom);
    assert.ok(found, 'the page rendered and measured');
    return JSON.parse(found[1].replace(/&quot;/g, '"').replace(/&amp;/g, '&'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
const px = (n) => Math.round(n);

test('at 390 px the primary button is alone and full width; the others share one row under it', { skip: !CHROME && 'no Chromium' }, () => {
  for (const names of [['Get & play', 'My List', 'Trailer']]) { // a show's hero, its Auto-get read from the app: below
    const m = measure(390, names);
    const [primary, ...rest] = m.buttons;
    assert.ok(Math.abs(primary.width - m.row.width) <= 1, `${names[0]}: ${px(primary.width)} of ${px(m.row.width)} px (before: half, beside My List)`);
    assert.ok(rest.every((b) => Math.abs(b.top - rest[0].top) <= 1), `${names.slice(1).join(', ')} on one row: tops ${rest.map((b) => px(b.top)).join(', ')}`);
    assert.ok(rest[0].top > primary.top, 'under the primary');
    assert.ok(rest.every((b) => b.left >= m.row.left - 1 && b.right <= m.row.right + 1), 'all within the row');
  }
});

// Day 34 (docs/UI.md "Day 34: the d28 browser tests on the default"): day 33 (#461, "Day 33: the phone title hero") hid
// this "Availability" heading on purpose and made the lone link a bordered row the width of the column, its words at the
// start and a chevron at the end (tests/d33_phone_hero.cjs). The day-28 test still measured the hidden heading (a 0 px box
// at x 0) and a link of its own width, which the two tests can't both have. What day 28 was for stays: the words are not
// centred in a full-width button; they start at the row's edge, and the row lines up with the column.
test('at 390 px a lone "Choose a version" lines up with the column, its words at the start, not centred', { skip: !CHROME && 'no Chromium' }, () => {
  const m = measure(390, ['Get & play', 'My List', 'Trailer']);
  assert.equal(m.headingShown, false, 'no heading over a lone link (day 33)');
  assert.ok(Math.abs(m.choose.left - m.aside.left) <= 1 && Math.abs(m.choose.right - m.aside.right) <= 1,
    `the row spans the column: ${px(m.choose.left)}-${px(m.choose.right)} of ${px(m.aside.left)}-${px(m.aside.right)}`);
  assert.ok(m.words.left - m.choose.left <= 16, `its words start at its edge, ${px(m.words.left - m.choose.left)} px in (centred: ${px((m.choose.width - m.words.width) / 2)})`);
});

test('guard: at 1440 px the buttons are one row, as before', { skip: !CHROME && 'no Chromium' }, () => {
  const m = measure(1440, ['Play S1 E1', 'My List', 'Trailer']);
  assert.ok(m.buttons.every((b) => Math.abs(b.top - m.buttons[0].top) <= 1), 'one line on a desktop');
  assert.ok(m.buttons[0].width < 300, 'the primary keeps its own width');
});

test('the desk\'s review: at 320-390 px no button\'s words spill out of it ("Following", a fourth button)', { skip: !CHROME && 'no Chromium' }, () => {
  for (const width of [320, 360, 390]) {
    for (const [names, small] of [[['Play S1 E1', 'My List', 'Trailer'], []],
      [['Resume S3 E4', 'My List', 'Trailer'], ['Start over']],
      [['Get & play', 'My List', 'Trailer'], ['Check again']]]) {
      const m = measure(width, names, small);
      assert.deepEqual(m.spill, [], `${width} px, ${[...names, ...small].join(', ')}: words spill out of ${m.spill.join(', ')}`);
      assert.ok(m.buttons.every((b) => b.left >= m.row.left - 1 && b.right <= m.row.right + 1), `${width} px: all within the row`);
    }
  }
});


// Round 2 (the blind judges preferred a rival's episode list: pictures, synopses, the whole width, no wall of Play
// buttons). A show's sheet at 1440 px, as renderEpisodes draws its rows (an owned row and one not here).
function episodes(width) {
  const dir = fs.mkdtempSync(path.join(process.env.TMPDIR || os.tmpdir(), 'cs-d28-eps-'));
  const sheets = [path.resolve('app/static/base.css'), path.resolve(process.env.D28L_CSS || 'app/static/styles.css')];
  const css = sheets.map((f) => `<link rel="stylesheet" href="${f}">`).join('');
  const icon = '<svg class="icon" width="18" height="18" aria-hidden="true"></svg>';
  const row = (n, have) => `<li class="episode${have ? '' : ' episode-no-file'}"><span class="episode-index">${n}</span>${have ? '<span class="episode-thumb"><img alt="" src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></span>' : '<span class="episode-placeholder">Not downloaded</span>'}`
    + `<div class="episode-text"><h4><span class="episode-code">S1 E${n} · </span>Episode ${n}</h4></div>`
    + (have ? `<button class="btn btn-secondary" type="button" aria-label="Play S1 E${n} Episode ${n}">${icon}<span>Play</span></button>`
      : `<button class="btn btn-quiet btn-sm" type="button" aria-label="Get and play S1 E${n} Episode ${n}">${icon}Get &amp; play</button>`) + `<p class="episode-overview">${'A synopsis of the episode. '.repeat(12)}</p></li>`;
  const script = `
    const box = (el) => { const r = el.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, width: r.width, height: r.height }; };
    const out = { body: box(document.querySelector('.title-body')), main: box(document.querySelector('.title-main')),
      titles: [...document.querySelectorAll('.episode-text')].map(box), buttons: [...document.querySelectorAll('.episode .btn')].map(box), thumbs: [...document.querySelectorAll('.episode-thumb')].map(box),
      indices: [...document.querySelectorAll('.episode-index')].map(box), states: [...document.querySelectorAll('.episode-placeholder')].map(box), font: getComputedStyle(document.querySelector('.episode-overview')).fontSize, overview: box(document.querySelector('.episode-overview')), sticky: getComputedStyle(document.querySelector('.episode-toolbar')).position };
    document.title = 'RESULT' + JSON.stringify(out);`;
  const html = `<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">${css}</head>
    <body style="margin:0"><dialog id="title-dialog" class="title-sheet" open style="position:static;width:${width - 240}px;max-width:none;margin:0;border:0;padding:0">
    <div class="title-body"><div class="title-main"><section class="title-section collection-episodes"><div class="episode-toolbar"><label class="select-wrap select-sm"><select><option>Season 1</option></select></label></div>
    <ul class="episode-list">${row(1, true)}${row(2, false)}</ul></section></div><aside class="title-aside"><dl class="credits"><dt>Starring</dt><dd>Someone</dd></dl></aside></div>
    </dialog><script>${script}</script></body></html>`;
  const file = path.join(dir, 'page.html');
  fs.writeFileSync(file, html);
  try {
    const dom = execFileSync(CHROME, ['--headless=new', '--no-sandbox', '--disable-gpu', `--window-size=${width},900`, `--user-data-dir=${dir}/profile`,
      '--allow-file-access-from-files', '--virtual-time-budget=3000', '--dump-dom', `file://${file}`],
    { encoding: 'utf8', timeout: 60000, stdio: ['ignore', 'pipe', 'ignore'] });
    const found = /<title>RESULT(.*?)<\/title>/s.exec(dom);
    assert.ok(found, 'the page rendered and measured');
    return JSON.parse(found[1].replace(/&quot;/g, '"').replace(/&amp;/g, '&'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test('round 2: at 1440 px a show\'s episodes take the sheet\'s width, with ordered frames, full synopses and explicit Play', { skip: !CHROME && 'no Chromium' }, () => {
  const m = episodes(1440);
  assert.ok(m.main.width > m.body.width * 0.85, `the list is ${px(m.main.width)} of ${px(m.body.width)} px (before: a column beside the credits)`);
  assert.ok(m.buttons[0].width > 60, 'local Play keeps its explicit visible word');
  assert.ok(m.indices[0].right <= m.thumbs[0].left && m.thumbs[0].right < m.titles[0].left && m.titles[0].right <= m.buttons[0].left, 'number, genuine frame, title and action follow reading order');
  assert.ok(m.states[0].left === m.thumbs[0].left && m.states[0].width === m.thumbs[0].width, 'truthful unavailable text reserves the same frame column without fake artwork');
  assert.ok(parseFloat(m.font) >= 16, 'desktop synopsis is at least 16px');
  assert.ok(m.thumbs.every((t) => t.width >= 150 && t.width <= 161), `a 160 px frame only for a local episode: ${m.thumbs.map((t) => px(t.width)).join(', ')}`);
  assert.ok(m.overview.height >= 50, `the long synopsis stays readable beyond two lines: ${px(m.overview.height)} px`);
  assert.ok(Math.abs(m.titles[0].left - m.titles[1].left) < 1, 'available and missing episode titles share one text column');
  assert.ok(Math.abs(m.buttons[0].right - m.buttons[1].right) < 1, 'available and missing episode actions align');
  assert.equal(m.sticky, 'sticky', 'the season picker stays in reach while the list scrolls');
});

// Round 10 area 5 (lead, Batch D): a show's hero in the app itself, Auto-get as setFollowState draws it (its words and
// name read from the page, never written here), off and on, at 320, 375 (iPhone SE/mini) and 390 px: Play alone, the
// rest on one row under it, no words spilling. At 380 px and under Auto-get is its icon alone, named.
const { launch, chrome } = require('./sheet_browser.js');
const SHOW = { id: 'tt0000060', kind: 'series', title: 'Layout Show', year: '2020', description: '', poster: null, backdrop: null,
  rating: '', runtime: '50 min', genres: [], cast: [], directors: [], trailer: 'https://example.test/trailer',
  episodes: [{ season: 1, episode: 1, title: 'Pilot', released: '2020-01-01T00:00:00Z', overview: '', still: null }] };
const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0, version: 'v1', episodes: [], summary: null };
for (const following of [false, true]) {
  test(`a show's hero at 320, 375 and 390 px, Auto-get ${following ? 'on' : 'off'} as the app draws it: one row under Play`,
    { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
      for (const width of [320, 375, 390]) {
        const b = await launch({ viewport: { width, height: 800 }, mobile: true, answers: {
          [`/api/entertainment/title/series/${SHOW.id}`]: SHOW, [`/api/entertainment/availability/series/${SHOW.id}`]: NOTHING,
          '/api/follows': following ? [{ title_id: SHOW.id, title: SHOW.title, kind: 'series', quality: 'auto', backfill: false, followed_at: 1764720000 }] : [],
        } });
        try {
          await b.open(`#/title/series/${SHOW.id}`);
          const m = await b.waitFor((on) => {
            const row = document.querySelector('#title-dialog[open] .hero-actions');
            const follow = row?.querySelector('.btn-follow');
            if (!follow || row.querySelector('.is-pending') || follow.ariaLabel !== (on ? 'Auto-get: on' : 'Auto-get new episodes')) return null;
            const box = (el) => { const r = el.getBoundingClientRect(); return { top: Math.round(r.top), left: r.left, right: r.right, width: r.width }; };
            const buttons = [...row.querySelectorAll('.btn')];
            return { row: box(row), buttons: buttons.map(box), words: follow.textContent.trim(), shown: follow.scrollWidth,
              spill: buttons.filter((x) => x.scrollWidth > x.clientWidth + 1).map((x) => x.textContent.trim()) };
          }, { what: `the hero at ${width} px with Auto-get ${following ? 'on' : 'off'}` }, following);
          const [primary, ...rest] = m.buttons;
          assert.equal(rest.length, 3, 'My List, Auto-get, Trailer');
          assert.ok(rest.every((x) => x.top === rest[0].top) && rest[0].top > primary.top,
            `${width} px: one row under Play (tops ${rest.map((x) => x.top).join('/')}; before: Trailer on a third row at 375 px)`);
          assert.ok(rest.every((x) => x.left >= m.row.left - 1 && x.right <= m.row.right + 1), `${width} px: within the row`);
          assert.deepEqual(m.spill, [], `${width} px: words spill out of ${m.spill.join(', ')}`);
          assert.equal(m.words, 'Auto-get', 'the words in the page (the icon alone shows them at no size)');
          if (width <= 380) assert.ok(rest[1].width <= 44, `${width} px: Auto-get is its icon alone (${rest[1].width} px)`);
          else assert.ok(rest[1].width > 60, `${width} px: Auto-get shows its words`);
        } finally {
          await b.close();
        }
      }
    });
}
