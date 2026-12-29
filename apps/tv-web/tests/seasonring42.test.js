'use strict';
// Day 42 (README "Day 42: Home's own look", the lead's review of the 720p renders): on a series' page the focused
// episode grows (scale 1.05) and wears a 6 px ring, and that ring's top cut across the bottom edge of the "Season 1"
// chip just above the rail (chip bottom ~350, ring top ~343 at 720p). The seasons row now keeps room below its chips,
// so the chip and the ring stay apart in every focus state: the first, second and far-right episode focused, and the
// chip itself focused over a resting rail.
// The real app (www/) runs in headless Chrome against a fake server (../../../tests/sheet_browser.js) at 1920x1080 and
// at 1280x720 (fit() scales the whole 1920 layout), driven with the remote's keys only. Every episode still is drawn,
// detailed art made here (an SVG of this file's own, so no rights questions), as a representative frame.
// Run: node --test tests/seasonring42.test.js. Skipped without Chrome or Chromium (CHROME=path to choose one).
// TV_WWW: another tree's www/ (the code before this change, to see it fail there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { launch, chrome, text } = require('../../../tests/sheet_browser.js');

const WWW = path.resolve(process.env.TV_WWW || path.join(__dirname, '..', 'www'));
const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const USER = 'sbx-member';

// A busy still: sky, ridges, a low sun, fine stripes and many small shapes; the ring must read against all of it.
function still(seed) {
  const hue = (seed * 47) % 360;
  let shapes = '';
  for (let i = 0; i < 60; i++) {
    const x = (i * 97 + seed * 31) % 480, y = 120 + ((i * 53 + seed * 17) % 150), r = 3 + (i % 7);
    shapes += `<circle cx="${x}" cy="${y}" r="${r}" fill="hsl(${(hue + i * 9) % 360},70%,${40 + (i % 5) * 8}%)" opacity=".8"/>`;
  }
  return '<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270" viewBox="0 0 480 270">'
    + `<defs><linearGradient id="s" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="hsl(${hue},60%,82%)"/>`
    + `<stop offset="1" stop-color="hsl(${(hue + 40) % 360},55%,30%)"/></linearGradient>`
    + '<pattern id="p" width="6" height="6" patternUnits="userSpaceOnUse"><path d="M0 6L6 0" stroke="#fff" stroke-opacity=".25"/></pattern></defs>'
    + '<rect width="480" height="270" fill="url(#s)"/><circle cx="360" cy="90" r="38" fill="#fff6d8"/>'
    + `<path d="M0 190 L90 120 L170 170 L260 100 L360 165 L480 115 L480 270 L0 270Z" fill="hsl(${(hue + 180) % 360},35%,22%)"/>`
    + '<rect y="200" width="480" height="70" fill="url(#p)"/>' + shapes + '</svg>';
}

const NAME = 'Zażółć gęślą jaźń: Kronika dalekiej północy';
const EPISODES = [];
for (const season of [1, 2]) {
  for (let e = 1; e <= (season === 1 ? 8 : 3); e++) {
    const id = 5000 + season * 100 + e;
    EPISODES.push({ season, episodes: [e], media: { id, title: `${NAME} S0${season}E0${e}`, kind: 'video',
      rel_path: `Shows/${NAME}/S0${season}E0${e}.mkv`, size: 1, mtime: 1, duration: 2580, position: e === 2 ? 900 : 0 } });
  }
}
const SHOW = { kind: 'series', name: NAME, title: { id: 'tt4200001', title: NAME, year: '2024' }, files: EPISODES };
const LIBRARY = [SHOW];
const answers = {
  '/api/auth/session': { authenticated: true, setup_required: false, username: USER, csrf_token: 'x', admin: false },
  '/api/library': { items: LIBRARY, total: LIBRARY.length, page: 1, page_size: 100 },
};
for (const f of EPISODES) answers[`/api/media/${f.media.id}/thumbnail`] = text(still(f.media.id), 'image/svg+xml');

// The focused element's box with its ring (read from its box-shadow, scaled with it and with fit()), every season
// chip's box (with its own ring when it has the focus), and the first episode's box.
function measure() {
  // Outer rings only (a selected chip's inset rim draws inside it): the widest blur-free spread.
  const ringOf = (el) => {
    let spread = 0;
    for (const part of (getComputedStyle(el).boxShadow || '').split(/,(?![^(]*\))/)) {
      const px = (part.match(/(-?\d+(?:\.\d+)?)px/g) || []).map(parseFloat);
      if (!/inset/.test(part) && px.length === 4 && !px[2]) spread = Math.max(spread, px[3]);
    }
    return spread * el.getBoundingClientRect().width / el.offsetWidth;
  };
  const box = (el) => {
    const r = el.getBoundingClientRect(), g = el.classList.contains('is-focus') ? ringOf(el) : 0;
    return { top: r.top - g, bottom: r.bottom + g, left: r.left - g, right: r.right + g, ring: g };
  };
  const el = document.querySelector('.screen.active .is-focus');
  if (!el) return null;
  const ep = document.querySelector('.screen.active .ep-rail .ep');
  const rail = document.querySelector('.screen.active .ep-rail');
  return { railTop: rail && rail.getBoundingClientRect().top, cls: String(el.className), text: (el.textContent || '').trim().slice(0, 30), focus: box(el),
    chips: Array.from(document.querySelectorAll('.screen.active .seasons .chip')).map(box), ep: ep && box(ep),
    scale: document.querySelector('.screen.active').getBoundingClientRect().width / 1920 };
}

async function start(viewport) {
  const b = await launch({ answers, viewport, staticDir: WWW,
    storage: { 'cs-tv:who': JSON.stringify({ user: USER, at: Date.now() }) } });
  await b.send('Page.navigate', { url: 'http://clearstream.test/static/index.html' });
  await b.waitFor(() => document.querySelector('.screen.active .is-focus'), { what: 'Home with the focus' });
  await wait(600);
  return b;
}
// Each press ends when the page has come to rest: the rail, the page and the focus ring all move by CSS transitions
// (.16-.3 s), and on a loaded box a fixed wait can end mid-glide, which read as a rail that jumped (#114: tops
// 355,338,338,338 at 720p; the page's translateY was still on its way). Endless animations (spinners) don't count.
async function press(b, k, n = 1) {
  for (let i = 0; i < n; i++) await b.key(k);
  await wait(450);
  await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect.getTiming().iterations !== Infinity),
    { what: 'the transitions after a key press to finish' });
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
  await b.waitFor(() => document.querySelectorAll('.screen.active .ep').length >= 8, { what: 'the episode rail' });
  await wait(400);
}
// The gap between the season chips' row and the rail, in the 1920 layout's pixels; it must be clear by 4 px or more.
function gapOf(m) {
  const chipsBottom = Math.max(...m.chips.map((c) => c.bottom));
  const below = /\bep\b/.test(m.cls) ? m.focus.top : m.ep.top;
  return (below - chipsBottom) / m.scale;
}

for (const viewport of [{ width: 1920, height: 1080 }, { width: 1280, height: 720 }]) {
  test(`S1. ${viewport.height}p: the focused episode's ring never touches the season chips (first, second, far right, chip)`, { skip }, async () => {
    const b = await start(viewport);
    try {
      await openShow(b);
      const seen = [];
      let m = null;
      for (let i = 0; i < 6; i++) {
        await press(b, 'ArrowDown');
        m = await b.evaluate(measure);
        if (m && /\bep\b/.test(m.cls)) break;
      }
      assert.ok(m && /\bep\b/.test(m.cls), 'Down from the buttons reaches the episode rail');
      assert.ok(m.chips.length >= 2, 'both seasons have a chip');
      seen.push(['first', m]);
      // Back to the rail's start, then the second and the far-right episode.
      await press(b, 'ArrowLeft', 8);
      seen.push(['first', await b.evaluate(measure)]);
      await press(b, 'ArrowRight');
      seen.push(['second', await b.evaluate(measure)]);
      await press(b, 'ArrowRight', 7);
      const last = await b.evaluate(measure);
      assert.match(last.text, /^E8/, 'the far-right episode (E8) has the focus');
      seen.push(['far right', last]);
      await press(b, 'ArrowLeft', 7);
      await press(b, 'ArrowUp');
      const chip = await b.evaluate(measure);
      assert.match(chip.cls, /\bchip\b/, 'Up from the rail reaches the season chips');
      seen.push(['chip', chip]);
      for (const [where, x] of seen) {
        if (where !== 'chip') assert.ok(x.focus.ring >= 6 * x.scale * 0.99, `${where}: the ring is drawn (${x.focus.ring})`);
        const gap = gapOf(x);
        if (process.env.SEASONRING_LOG) console.log(`${viewport.height}p ${where}: gap ${gap.toFixed(1)} px`);
        assert.ok(gap >= 4, `${where} (${x.text}): the ring and the season chips are apart, gap ${gap.toFixed(1)} px`);
      }
      // Nothing jumps: moving along the rail keeps its row at one height (the chip scrolls the page, by design).
      const tops = seen.filter(([w]) => w !== 'chip').map(([, x]) => Math.round(x.railTop));
      assert.ok(Math.max(...tops) - Math.min(...tops) <= 1, `the rail stays put (${tops})`);
      assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
    } finally { await b.close(); }
  });
}
