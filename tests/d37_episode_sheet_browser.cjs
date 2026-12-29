'use strict';
// Day 37 (a phone screenshot, "fix this"): a show's "Seasons & episodes" sheet scrolled down at phone sizes, in a
// real browser (headless Chrome with touch; tests/sheet_browser.js). Ten episodes in season 1: one here, one
// downloading, eight not here; a second season so the Season picker shows, as on the owner's show.
// E1  Nothing draws over the sheet's bar: elementFromPoint at the bar title's left edge is the title, at 390 × 844 and
//     430 × 932, and the page logs no error. (The owner's grey "❯" tab on the left edge was iOS's own stashed
//     Picture-in-Picture window, drawn by the system above every app; this guards the page's side of it.)
// E2  The count line adds up to the season: "1 ready · 1 downloading · 8 not downloaded" (before: "8 not downloaded ·
//     1 downloading", one episode short).
// E3  Every row says where its episode is (Ready, Downloading, Not downloaded): the ▶ is the same on all of them.
// E1 also: the status picker keeps its width beside the (longer) count line.
// E4  The stuck season bar is solid and flush under the sheet's bar, so the row scrolling under it is cut cleanly.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_episode_sheet_browser.cjs. Skipped without Chrome or Chromium.
// On the base (CS_STATIC_DIR=<base>/app/static): E2 and E3 fail; E1 and E4 pass (guards).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0000370';
const ep = (season, episode) => ({ season, episode, title: `Episode ${episode} name`, released: `2015-06-${10 + episode}`,
  overview: 'A sandbox episode overview that runs onto two lines at a phone width.' });
const EPS = [...Array.from({ length: 10 }, (_, i) => ep(1, i + 1)), ep(2, 1), ep(2, 2)];
const SHOW = { id: ID, kind: 'series', title: 'Sandbox Robot', year: '2015', description: 'A show.', poster: null, backdrop: null,
  genres: ['Drama'], cast: [], directors: [], runtime: '45 min', episodes: EPS };
const COPY = { media: { id: 7, title: 'S01E01.mkv', rel_path: 'x/S01E01.mkv', kind: 'video', size: 1e9, browser_playable: true, mime: 'video/mp4', mtime: 1 },
  season: 1, episodes: [1], position: 0, duration: 0, added_by: null };
const DL = { hash: 'a'.repeat(40), name: 'S01E02', phase: 'downloading', progress: 0.4, season: 1, episodes: [2], seasons: [1], eta: 300 };
const status = (e) => (e.season === 1 && e.episode === 1 ? 'ready' : e.season === 1 && e.episode === 2 ? 'downloading' : 'missing');
const AVAIL = { partial: false, local: [COPY], downloads: [DL], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1',
  episodes: EPS.map((e) => ({ ...e, status: status(e), media_ids: status(e) === 'ready' ? [7] : [] })),
  summary: { seasons: 2, ready: 1, specials_ready: 0, missing: 10, downloading: 1, upcoming: 0, unknown: 0, total: 12, complete: false } };
const answers = { [`/api/entertainment/title/series/${ID}`]: SHOW, [`/api/entertainment/availability/series/${ID}`]: AVAIL, [`/api/follows/${ID}`]: { following: false } };

// The sheet open and scrolled so the 7th row sits just under the stuck season bar (where the owner's screenshot was).
async function scrolled(width, height) {
  const b = await launch({ viewport: { width, height }, mobile: true, answers });
  try {
    await b.open(`#/title/series/${ID}`);
    await b.waitFor(() => document.querySelectorAll('#title-dialog[open] .episode').length === 10
      && document.querySelector('#title-dialog .season-completion')?.textContent, { what: 'the season\'s rows and its count' });
    await b.evaluate(() => {
      const d = document.querySelector('#title-dialog');
      d.scrollTop += d.querySelectorAll('.episode')[6].getBoundingClientRect().top - d.querySelector('.sheet-bar').getBoundingClientRect().bottom - 60;
    });
    await b.waitFor(() => document.querySelector('#title-dialog .episode-toolbar').classList.contains('is-stuck'), { what: 'the season bar stuck' });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

for (const [w, h] of [[390, 844], [430, 932]]) {
  test(`E1. nothing draws over the sheet's bar at ${w} × ${h}`, { skip }, async () => {
    const b = await scrolled(w, h);
    try {
      const r = await b.evaluate(() => {
        const t = document.querySelector('#title-bar-title'), box = t.getBoundingClientRect();
        const hit = document.elementFromPoint(box.left + 1, box.top + box.height / 2);
        return { text: t.textContent, w: box.width, hit: hit && `${hit.tagName}.${hit.className}`, ok: t.contains(hit) };
      });
      assert.equal(r.text, 'Sandbox Robot', 'the bar carries the show\'s name once scrolled');
      assert.ok(r.w > 0, 'and it is drawn');
      assert.ok(r.ok, `elementFromPoint at the title's left edge is the title, not ${r.hit}`);
      // The longer count line spans both pickers' columns; it must not size them (it squeezed "All episodes" to
      // "All episo…" at 430 px until it stopped counting towards the columns' width).
      const filter = await b.evaluate(() => document.querySelector('#title-dialog select[aria-label="Episode status"]').getBoundingClientRect().width);
      assert.ok(filter >= 140, `the status picker keeps room for "All episodes" (${filter} px)`);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

test('E2. the count line adds up to the season\'s episodes', { skip }, async () => {
  const b = await scrolled(390, 844);
  try {
    const line = await b.evaluate(() => document.querySelector('#title-dialog .season-completion').textContent);
    assert.equal(line, '1 ready · 1 downloading · 8 not downloaded');
    const sum = line.split(' · ').map((part) => Number(/^(\d+) /.exec(part)?.[1] ?? NaN)).reduce((a, n) => a + n, 0);
    assert.equal(sum, 10, `before: "8 not downloaded · 1 downloading" said 9 of 10 (the one here wasn't counted): ${line}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('E3. every row says where its episode is; the ▶ alone does not', { skip }, async () => {
  const b = await scrolled(390, 844);
  try {
    const rows = await b.evaluate(() => [...document.querySelectorAll('#title-dialog .episode')].map((li) => {
      const s = li.querySelector('.episode-state');
      return { state: s && getComputedStyle(s).display !== 'none' ? s.textContent : null, color: s && getComputedStyle(s).color };
    }));
    // #309: a row not here names what its ▶ does (before: "Not downloaded", no hint that a tap starts it).
    assert.deepEqual(rows.map((r) => r.state), ['Ready', 'Downloading · 40%', ...Array(8).fill('Get & play')],
      'before: the eight rows not here said nothing, so every row was the same grey ▶');
    const quiet = await b.evaluate(() => getComputedStyle(document.querySelector('.episode-state:not(.is-downloading)')).color);
    assert.equal(rows[2].color, quiet, '"Get & play" is the quiet grey, not a warning on eight rows');
  } finally {
    await b.close();
  }
});

test('E4. the stuck season bar is solid and flush under the sheet bar; the row under it is cut cleanly', { skip }, async () => {
  const b = await scrolled(390, 844);
  try {
    // Stuck, it fades from clear to solid (a short transition); once settled the rows must not show through.
    await b.waitFor(() => /^rgb\(/.test(getComputedStyle(document.querySelector('#title-dialog .episode-toolbar')).backgroundColor),
      { timeout: 3000, what: 'the stuck bar settled solid' });
    const r = await b.evaluate(() => {
      const bar = document.querySelector('#title-dialog .sheet-bar').getBoundingClientRect();
      const tool = document.querySelector('#title-dialog .episode-toolbar');
      const t = tool.getBoundingClientRect();
      const bg = getComputedStyle(tool).backgroundColor;
      // A point just above the toolbar's bottom edge, at the left gutter where a row's title would show through.
      const hit = document.elementFromPoint(24, t.bottom - 3);
      return { gap: t.top - bar.bottom, bg, inBar: tool.contains(hit) || hit === tool, left: t.left, right: t.right, vw: innerWidth };
    });
    assert.ok(r.gap <= 0 && r.gap > -2, `flush under the sheet bar (gap ${r.gap} px)`);
    assert.match(r.bg, /^rgb\(\d+, \d+, \d+\)$/, `opaque, not a tint the rows draw through (${r.bg})`);
    assert.ok(r.left <= 0 && r.right >= r.vw, 'full-bleed: no side gaps the rows show through');
    assert.ok(r.inBar, 'the row scrolling under it is hidden by the bar');
  } finally {
    await b.close();
  }
});

// Round 2 (the desk's review, docs/days/day37-pr537-review.md finding 1): contain:inline-size on the count line, meant
// for the two-picker toolbar, squeezed it to the 10 px grid gap when no picker shows, one word per line. A one-season
// show nothing of which is known yet: no Season picker, no filter, the line alone says "Checking downloads…".
const ONE_ID = 'tt0000371';
const ONE = { ...SHOW, id: ONE_ID, title: 'Sandbox One', episodes: [1, 2, 3].map((n) => ep(1, n)) };
const CHECKING = { partial: true, local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
for (const [w, h] of [[320, 700], [390, 844], [430, 932]]) {
  test(`E5. a one-season show while downloads are checked: the count line is one line, not a word per line, at ${w} px`, { skip }, async () => {
    const b = await launch({ viewport: { width: w, height: h }, mobile: true, answers: {
      [`/api/entertainment/title/series/${ONE_ID}`]: ONE, [`/api/entertainment/availability/series/${ONE_ID}`]: CHECKING, [`/api/follows/${ONE_ID}`]: { following: false } } });
    try {
      await b.open(`#/title/series/${ONE_ID}`);
      await b.waitFor(() => document.querySelector('#title-dialog[open] .season-completion')?.textContent === 'Checking downloads…', { what: 'the checking line' });
      const r = await b.evaluate(() => {
        const line = document.querySelector('#title-dialog .season-completion'), box = line.getBoundingClientRect();
        const pickers = [...document.querySelectorAll('#title-dialog .episode-toolbar .select-wrap')].map((l) => l.hidden);
        return { w: box.width, h: box.height, lh: parseFloat(getComputedStyle(line).lineHeight) || parseFloat(getComputedStyle(line).fontSize) * 1.6, pickers };
      });
      assert.deepEqual(r.pickers, [true, true], 'no picker shows (the layout that broke)');
      // The grid sizes the line to its own words (~159 px; 143 px on 38a843b8): far from the 10 px gap it shrank to.
      assert.ok(r.w >= 120, `the line keeps its width (${r.w} px; 10 px on 792902b5)`);
      assert.ok(r.h < r.lh * 1.5, `one line tall (${r.h} px for a ${r.lh} px line)`);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

// Round 2 (finding 2): summary() leaves season 0 out, so with only a special here the show isn't "owned" and Specials'
// line had no other count: it read "1 ready" alone, which Day 28 rules out. "N ready" only beside what isn't here.
test('E6. Specials with one special here never reads "N ready" alone', { skip }, async () => {
  const SP_ID = 'tt0000372';
  const show = { ...SHOW, id: SP_ID, title: 'Sandbox Specials', episodes: [ep(0, 1), ep(0, 2), ep(1, 1), ep(1, 2)] };
  const copy = { ...COPY, season: 0, episodes: [1] };
  const stat = (e) => (e.season === 0 && e.episode === 1 ? 'ready' : 'missing');
  const avail = { ...AVAIL, local: [copy], downloads: [], episodes: show.episodes.map((e) => ({ ...e, status: stat(e), media_ids: stat(e) === 'ready' ? [7] : [] })),
    summary: { seasons: 1, ready: 0, specials_ready: 1, missing: 2, downloading: 0, upcoming: 0, unknown: 0, total: 2, complete: false } };
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    [`/api/entertainment/title/series/${SP_ID}`]: show, [`/api/entertainment/availability/series/${SP_ID}`]: avail, [`/api/follows/${SP_ID}`]: { following: false } } });
  try {
    await b.open(`#/title/series/${SP_ID}`);
    await b.waitFor(() => document.querySelectorAll('#title-dialog[open] .episode').length === 2 && document.querySelector('#title-dialog select[aria-label="Season"]'), { what: 'season 1\'s rows' });
    await b.evaluate(() => { const s = document.querySelector('#title-dialog select[aria-label="Season"]'); s.value = '0'; s.dispatchEvent(new Event('change')); });
    await b.waitFor(() => document.querySelector('#title-dialog .episode .episode-code')?.textContent.startsWith('S0 '), { what: 'the specials' });
    const line = await b.evaluate(() => document.querySelector('#title-dialog .season-completion').textContent);
    assert.doesNotMatch(line, /ready/, `before: "1 ready" alone on Specials (${line})`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// Follow-up (the desk's #537 r2 review, docs/days/day37-537r2-review.md): with fewer than two pickers the columns were
// max-content and the count line spans them, so a long line on a one-season show widened the toolbar past the sheet and
// the sheet scrolled sideways ("1 ready · 1 downloading · 6 not downloaded · 2 unaired · 1 dates unknown": a 449 px
// toolbar in a 469 px sheet at 430). The line wraps instead; the one picker keeps room for "All episodes".
const LONG_ID = 'tt0000373';
const longEp = (n) => ({ ...ep(1, n), released: n === 11 ? null : n >= 9 ? '2099-01-01' : ep(1, n).released });
const LONG = { ...SHOW, id: LONG_ID, title: 'Sandbox Long', episodes: Array.from({ length: 11 }, (_, i) => longEp(i + 1)) };
const longStat = (e) => (e.episode === 1 ? 'ready' : e.episode === 2 ? 'downloading' : e.episode === 11 ? 'unknown' : e.episode >= 9 ? 'upcoming' : 'missing');
const LONG_AVAIL = { ...AVAIL, episodes: LONG.episodes.map((e) => ({ ...e, status: longStat(e), media_ids: longStat(e) === 'ready' ? [7] : [] })),
  summary: { seasons: 1, ready: 1, specials_ready: 0, missing: 6, downloading: 1, upcoming: 2, unknown: 1, total: 11, complete: false } };
for (const [w, h] of [[320, 700], [390, 844], [430, 932]]) {
  test(`E7. a long count line on a one-season show wraps; the sheet never scrolls sideways at ${w} px`, { skip }, async () => {
    const b = await launch({ viewport: { width: w, height: h }, mobile: true, answers: {
      [`/api/entertainment/title/series/${LONG_ID}`]: LONG, [`/api/entertainment/availability/series/${LONG_ID}`]: LONG_AVAIL, [`/api/follows/${LONG_ID}`]: { following: false } } });
    try {
      await b.open(`#/title/series/${LONG_ID}`);
      await b.waitFor(() => /dates unknown/.test(document.querySelector('#title-dialog[open] .season-completion')?.textContent || ''), { what: 'the long count line' });
      await b.evaluate(() => document.fonts.ready.then(() => true));
      const r = await b.evaluate(() => {
        const d = document.querySelector('#title-dialog'), tool = document.querySelector('#title-dialog .episode-toolbar');
        const filter = document.querySelector('#title-dialog select[aria-label="Episode status"]');
        return { line: document.querySelector('#title-dialog .season-completion').textContent, sw: d.scrollWidth, cw: d.clientWidth,
          tool: tool.getBoundingClientRect().right, filter: filter.clientWidth,
          // what "All episodes" needs unclipped: its words in the select's font plus the padding (the arrow sits in it)
          needs: (() => { const cs = getComputedStyle(filter), c = document.createElement('canvas').getContext('2d'); c.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`; // cs.font is "" in Chrome
            return Math.ceil(c.measureText(filter.selectedOptions[0].textContent).width + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight)); })() };
      });
      assert.equal(r.line, '1 ready · 1 downloading · 6 not downloaded · 2 unaired · 1 dates unknown');
      assert.ok(r.sw <= r.cw, `the sheet doesn't scroll sideways (scrollWidth ${r.sw} > clientWidth ${r.cw})`);
      assert.ok(r.tool <= w, `the toolbar ends inside the screen (${r.tool} px)`);
      assert.ok(r.filter >= r.needs, `"All episodes" isn't cut to "All episo…" (${r.filter} px of ${r.needs} needed)`);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

// Follow-up (the desk's #537 r4 review): a show with two seasons, nothing here and the download list unreachable shows
// only the Season picker (no status filter) beside a long count line. Both columns shrinking let that line squeeze the
// picker at 320 px to "Season 1 · 10 epi…"; while the Season picker shows it keeps its words and the line wraps.
const LONE_ID = 'tt0000374';
const loneEp = (season, n) => ({ ...ep(season, n), released: season === 1 && n === 10 ? null : season === 1 && n >= 8 ? '2099-01-01' : ep(season, n).released });
const LONE = { ...SHOW, id: LONE_ID, title: 'Sandbox Lone', episodes: [...Array.from({ length: 10 }, (_, i) => loneEp(1, i + 1)), loneEp(2, 1), loneEp(2, 2)] };
const loneStat = (e) => (e.season === 1 && e.episode === 10 ? 'unknown' : e.season === 1 && e.episode >= 8 ? 'upcoming' : 'missing');
const LONE_AVAIL = { ...AVAIL, local: [], downloads: [], downloads_error: 'unreachable',
  episodes: LONE.episodes.map((e) => ({ ...e, status: loneStat(e), media_ids: [] })),
  summary: { seasons: 2, ready: 0, specials_ready: 0, missing: 9, downloading: 0, upcoming: 2, unknown: 1, total: 12, complete: false } };
for (const [w, h] of [[320, 700], [390, 844], [430, 932]]) {
  test(`E8. the Season picker alone beside a long count line reads in full and the sheet never scrolls sideways at ${w} px`, { skip }, async () => {
    const b = await launch({ viewport: { width: w, height: h }, mobile: true, answers: {
      [`/api/entertainment/title/series/${LONE_ID}`]: LONE, [`/api/entertainment/availability/series/${LONE_ID}`]: LONE_AVAIL, [`/api/follows/${LONE_ID}`]: { following: false } } });
    try {
      await b.open(`#/title/series/${LONE_ID}`);
      await b.waitFor(() => /download status unavailable/.test(document.querySelector('#title-dialog[open] .season-completion')?.textContent || ''), { what: 'the long count line' });
      await b.evaluate(() => document.fonts.ready.then(() => true));
      const r = await b.evaluate(() => {
        const d = document.querySelector('#title-dialog'), season = document.querySelector('#title-dialog .episode-toolbar .select-wrap:first-child select');
        const cs = getComputedStyle(season), c = document.createElement('canvas').getContext('2d');
        c.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`; // cs.font is "" in Chrome
        return { line: document.querySelector('#title-dialog .season-completion').textContent, sw: d.scrollWidth, cw: d.clientWidth,
          filterHidden: document.querySelector('#title-dialog select[aria-label="Episode status"]').closest('label').hidden,
          label: season.selectedOptions[0].textContent, has: season.clientWidth,
          needs: Math.ceil(c.measureText(season.selectedOptions[0].textContent).width + parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight)) };
      });
      assert.equal(r.line, '2 unaired · 1 dates unknown · download status unavailable');
      assert.equal(r.filterHidden, true, 'only the Season picker shows');
      assert.equal(r.label, 'Season 1 · 10 episodes');
      // 2 px of slack (the lead): at the fix it fits exactly (185 of 185 at 320, 193 of 193 at 390 and 430), so a sub-pixel font
      // difference shouldn't flake it; before the fix it was 52 and 11 px short.
      assert.ok(r.has + 2 >= r.needs, `"${r.label}" reads in full (${r.has} px of ${r.needs} needed)`);
      assert.ok(r.sw <= r.cw, `the sheet doesn't scroll sideways (scrollWidth ${r.sw} > clientWidth ${r.cw})`);
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}
