'use strict';
// Day 42 round 2 (README "Day 42: Home's own look", the R1 review of #794). Two title-page faults the Day 42 head made:
// - A short series page (a one-line name and two metadata lines, or one cast line) ran the focused episode's ring off
//   the bottom of the screen. Down twice from Play reaches the rail; makePage (app.js) keeps the page at its top while
//   the episode starts above 60 % of the screen, and the 30 px the seasons row gained for seasonring42 pushed the
//   grown episode (scale 1.05) and its 6 px ring 13.4 px (8.2 px with one cast line) past the bottom.
// - A name with no spaces (2,533 px of letters in the 1,048 px heading) was cut off at the right, mid-word; one that
//   fits two lines showed only its first 1,048 px.
// The real app (www/) runs in headless Chrome against a fake server (../../../tests/sheet_browser.js) at 1920x1080 and
// at 1280x720 (fit() scales the whole 1920 layout), driven with the remote's keys only. Stills are made here.
// Run: node --test tests/title42.test.js. Skipped without Chrome or Chromium (CHROME=path to choose one).
// TV_WWW: another tree's www/ (the code before this change, to see it fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { launch, chrome, text } = require('../../../tests/sheet_browser.js');

const WWW = path.resolve(process.env.TV_WWW || path.join(__dirname, '..', 'www'));
const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const USER = 'sbx-member';
const still = (seed) => '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270">'
  + `<rect width="480" height="270" fill="hsl(${(seed * 47) % 360},45%,40%)"/><circle cx="360" cy="90" r="38" fill="#fff6d8"/></svg>`;

// A series in the library, 6 episodes of season 1 and 2 of season 2, with the title's own facts in `extra`.
function fixture(name, extra) {
  const files = [];
  for (const [season, count] of [[1, 6], [2, 2]]) {
    for (let e = 1; e <= count; e++) {
      const id = 7000 + season * 100 + e;
      files.push({ season, episodes: [e], media: { id, title: `${name} S0${season}E0${e}`, kind: 'video',
        rel_path: `Shows/${name}/S0${season}E0${e}.mkv`, size: 1, mtime: 1, duration: 2580, position: 0 } });
    }
  }
  const title = Object.assign({ id: 'tt4200042', kind: 'series', title: name, year: '2024' }, extra);
  const answers = {
    '/api/auth/session': { authenticated: true, setup_required: false, username: USER, csrf_token: 'x', admin: false },
    '/api/library': { items: [{ kind: 'series', name, title, files }], total: 1, page: 1, page_size: 100 },
    '/api/entertainment/title/series/tt4200042': title,
  };
  for (const f of files) answers[`/api/media/${f.media.id}/thumbnail`] = text(still(f.media.id), 'image/svg+xml');
  return answers;
}
// The reviewer's two short pages: a one-line name over two lines of facts; a one-line name, one line of facts and cast.
const FACTS = { runtime: '58m', genres: ['Science Fiction & Fantasy', 'Action & Adventure'], rating: '8.4',
  certification: 'TV-MA', descriptors: [] };
const SHORT = [
  ['two metadata lines', fixture('Dune', Object.assign({}, FACTS))],
  ['one cast line', fixture('Dune', { runtime: '58m', genres: ['Drama'], cast: ['Ada Lovelace', 'Grace Hopper'] })],
];

async function start(answers, viewport) {
  const b = await launch({ answers, viewport, staticDir: WWW,
    storage: { 'cs-tv:who': JSON.stringify({ user: USER, at: Date.now() }) } });
  await b.send('Page.navigate', { url: 'http://clearstream.test/static/index.html' });
  await b.waitFor(() => document.querySelector('.screen.active .is-focus'), { what: 'Home with the focus' });
  await wait(600);
  return b;
}
async function press(b, k, n = 1) {
  for (let i = 0; i < n; i++) await b.key(k);
  await wait(450);
}
async function openShow(b) {
  await press(b, 'ArrowUp', 7);
  const order = ['home', 'search', 'films', 'series', 'mylist', 'settings'];
  for (let i = 0; i < 10; i++) {
    const at = await b.evaluate(() => document.querySelector('.screen.active .is-focus')?.getAttribute('data-tab') || null);
    if (at === 'series') break;
    await press(b, !at || order.indexOf(at) < order.indexOf('series') ? 'ArrowRight' : 'ArrowLeft');
  }
  await press(b, 'Enter');
  await b.waitFor(() => document.querySelector('.screen.active .cards-grid .card'), { what: 'the series grid' });
  await press(b, 'ArrowDown');
  await press(b, 'Enter');
  await b.waitFor(() => document.querySelectorAll('.screen.active .ep').length >= 6, { what: 'the episode rail' });
  await wait(400);
}

// The focused element with its ring (the widest blur-free outer spread of its box-shadow, scaled with it and fit()),
// the season chips' bottom and the screen, all in the window's pixels.
function measure() {
  const el = document.querySelector('.screen.active .is-focus');
  if (!el) return null;
  let spread = 0;
  for (const part of (getComputedStyle(el).boxShadow || '').split(/,(?![^(]*\))/)) {
    const px = (part.match(/(-?\d+(?:\.\d+)?)px/g) || []).map(parseFloat);
    if (!/inset/.test(part) && px.length === 4 && !px[2]) spread = Math.max(spread, px[3]);
  }
  const r = el.getBoundingClientRect(), g = spread * r.width / el.offsetWidth;
  const chips = Array.from(document.querySelectorAll('.screen.active .seasons .chip')).map((c) => c.getBoundingClientRect().bottom);
  const head = document.querySelector('.screen.active .t-head');
  const metaLines = Math.round(head.querySelector('.meta').getBoundingClientRect().height
    / parseFloat(getComputedStyle(head.querySelector('.meta')).lineHeight || '1') || 0);
  return { cls: String(el.className), ring: g, top: r.top - g, bottom: r.bottom + g, left: r.left - g, right: r.right + g,
    chipsBottom: Math.max(...chips), vw: innerWidth, vh: innerHeight, metaLines,
    people: !!head.querySelector('.t-people'), h1Height: head.querySelector('h1').getBoundingClientRect().height,
    scale: document.querySelector('.screen.active').getBoundingClientRect().width / 1920,
    parts: Array.from(head.children).map((c) => c.className + ':' + Math.round(c.getBoundingClientRect().height)).join(' ') };
}

for (const viewport of [{ width: 1920, height: 1080 }, { width: 1280, height: 720 }]) {
  for (const [what, answers] of SHORT) {
    test(`T1. ${viewport.height}p, a short page (${what}): Down twice, the focused episode's whole ring is on screen`, { skip }, async () => {
      const b = await start(answers, viewport);
      try {
        await openShow(b);
        const at = await b.evaluate(measure);
        assert.ok(at.h1Height / at.scale < 120, `the name is one line (${at.h1Height})`);
        if (what === 'one cast line') assert.ok(at.people, 'the cast line is shown');
        else assert.ok(!at.people, 'no cast line');
        await press(b, 'ArrowDown', 2);
        const m = await b.evaluate(measure);
        assert.match(m.cls, /\bep\b/, 'Down twice reaches the episode rail');
        assert.ok(m.ring >= 6 * m.scale * 0.99, `the ring is drawn (${m.ring})`);
        if (process.env.TITLE42_LOG) console.log(viewport.height + 'p ' + what, JSON.stringify(m));
        assert.ok(m.top >= 0 && m.left >= 0, `the ring's top and left are on screen (${m.top.toFixed(1)}, ${m.left.toFixed(1)})`);
        assert.ok(m.bottom <= m.vh, `the ring's bottom is on screen: ${(m.bottom - m.vh).toFixed(1)} px past ${m.vh}`);
        assert.ok(m.right <= m.vw, `the ring's right is on screen (${m.right.toFixed(1)})`);
        assert.ok((m.top - m.chipsBottom) / m.scale >= 4, `the ring and the season chips stay apart (${((m.top - m.chipsBottom) / m.scale).toFixed(1)})`);
        // Along the rail and back up to the chips, every ring stays on screen.
        for (const [k, n] of [['ArrowRight', 1], ['ArrowRight', 4], ['ArrowLeft', 5], ['ArrowUp', 1]]) {
          await press(b, k, n);
          const x = await b.evaluate(measure);
          assert.ok(x.top >= 0 && x.bottom <= x.vh, `${k}×${n}: ${x.cls} ${x.top.toFixed(1)}..${x.bottom.toFixed(1)} on a ${x.vh} screen`);
        }
        assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
      } finally { await b.close(); }
    });
  }

  // A name with no spaces: the reviewer's (about 2,533 px at the heading's 80 px, more than two 1,048 px lines) breaks
  // between letters onto two lines and ends in "…" like any long name; one that fits two lines is shown whole.
  for (const [what, NAME, whole] of [['2,533 px', 'Zażółćgęśląjaźńkronikadalekiejpółnocyzimowegoświtunadmorskiego', false],
    ['two lines long', 'Zażółćgęśląjaźńkronikadalekiejpółnocyzimowegoświtu', true]]) {
    test(`T2. ${viewport.height}p: a name with no spaces (${what}) wraps inside the heading, never cut off at the side`, { skip }, async () => {
      const b = await start(fixture(NAME, { runtime: '58m' }), viewport);
      try {
        await openShow(b);
        const m = await b.evaluate(() => {
          const h1 = document.querySelector('.screen.active .t-head h1'), head = h1.parentNode;
          const probe = document.createElement('span');
          probe.textContent = h1.textContent;
          probe.style.whiteSpace = 'nowrap'; // CSSOM, which the page's CSP allows: the name's own width on one line
          h1.appendChild(probe);
          const one = probe.getBoundingClientRect().width;
          probe.remove();
          const r = h1.getBoundingClientRect(), s = document.querySelector('.screen.active').getBoundingClientRect().width / 1920;
          const lh = parseFloat(getComputedStyle(h1).lineHeight);
          return { one: one / s, scrollW: h1.scrollWidth, clientW: h1.clientWidth, scrollH: h1.scrollHeight, clientH: h1.clientHeight,
            lines: Math.round(h1.clientHeight / lh), right: r.right, vw: innerWidth,
            headRight: head.getBoundingClientRect().right - parseFloat(getComputedStyle(head).paddingRight) * s };
        });
        if (process.env.TITLE42_LOG) console.log(viewport.height + 'p unbroken ' + what, JSON.stringify(m));
        assert.ok(m.one > (whole ? 1048 : 2400), `the fixture is a long unbroken name (${m.one.toFixed(0)} px)`);
        assert.ok(m.scrollW <= m.clientW + 1, `nothing runs past the heading's side (${m.scrollW} > ${m.clientW})`);
        assert.equal(m.lines, 2, 'it wraps onto two lines');
        if (whole) assert.ok(m.scrollH <= m.clientH + 1, `the whole name is shown (${m.scrollH} > ${m.clientH})`);
        assert.ok(m.right <= m.headRight + 1 && m.right <= m.vw, 'the heading stays in its column');
        assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
      } finally { await b.close(); }
    });
  }
}
