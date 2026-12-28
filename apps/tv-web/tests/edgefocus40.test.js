'use strict';
// Day 40 P0 (README "Day 40: a focused card is never cut at a pane's edge"). A focused card grows (scale 1.08) and
// wears a 6 px ring; the Search results pane clipped at its own left edge with no room for either, so the left
// column's card lost 8 px of picture and its ring on that side. Home's rows cut the ring's top by 2 px the same way.
// Here the real app (www/) runs in headless Chrome at 1920x1080 against a fake server
// (../../../tests/sheet_browser.js), is driven with the remote's keys only, and every focused card's box with its
// ring must lie inside every box that clips it (each ancestor whose overflow is not visible).
// Run: node --test tests/edgefocus40.test.js. Skipped without Chrome or Chromium (CHROME=path to choose one).
// TV_WWW: another tree's www/ (the code before this change, to see it fail there).
// Timing (#186): after each key the test waits until the slide and the lift have stopped (no finite animation
// running, the focused box and every scroller still across two frames), never a fixed time. Fixed waits measured
// mid-slide on a loaded machine (E2/E3 red at load ~13-24, green on rerun; the E3 red read one ring as 1.01 of
// 6.48 px, its box-shadow still in its .16 s transition, focus not lost); with every transition 4x slower the
// old waits fail E1-E3 and these pass, and the www from before Day 40 still fails E1 and E2.
// E1  Search: the left column's card (the one by the keyboard), then every column and the rows below it
// E2  Home: the first card of each row, and the cards to its right
// E3  Films, Series and My List grids: the first row's first and last columns, and the rows below
// E4  A series' page: the episode rail's first episode and the ones to its right (lift 1.05)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { launch, chrome } = require('../../../tests/sheet_browser.js');

const WWW = path.resolve(process.env.TV_WWW || path.join(__dirname, '..', 'www'));
const skip = !chrome() && 'no Chrome or Chromium';
const USER = 'sbx-member';

function film(i) {
  const name = `Edge Film ${String(i).padStart(2, '0')}`;
  return { kind: 'movie', name, year: '2024', title: { id: `tt10000${String(i).padStart(2, '0')}`, title: name },
    files: [{ media: { id: i, title: name, kind: 'video', rel_path: `Films/${name}.mp4`, size: 1, mtime: 1 } }] };
}
function show(i) {
  const name = `Edge Show ${String(i).padStart(2, '0')}`;
  const files = [1, 2, 3].map((e) => ({ season: 1, episodes: [e],
    media: { id: 1000 + i * 10 + e, title: `${name} S01E0${e}`, kind: 'video', rel_path: `Shows/${name}/S01E0${e}.mkv`, size: 1, mtime: 1 } }));
  return { kind: 'series', name, title: { id: `tt20000${String(i).padStart(2, '0')}`, title: name }, files };
}
const LIBRARY = [...Array.from({ length: 22 }, (_, i) => film(i + 1)), ...Array.from({ length: 12 }, (_, i) => show(i + 1))];
const answers = {
  '/api/auth/session': { authenticated: true, setup_required: false, username: USER, csrf_token: 'x', admin: false },
  '/api/library': { items: LIBRARY, total: LIBRARY.length, page: 1, page_size: 100 },
  '/api/entertainment/watchlist': LIBRARY.slice(0, 14).map((it) => ({ ...it.title, kind: it.kind })),
};

// The focused element, how far its box with its ring reaches past each box that clips it (positive: cut off), and the
// worst of those. The ring's width is read from its box-shadow (the outermost solid shadow, scaled with the card), not assumed.
function measure() {
  const el = document.querySelector('.screen.active .is-focus');
  if (!el) return null;
  const shadow = getComputedStyle(el).boxShadow || '';
  const px = (shadow.match(/(-?\d+(?:\.\d+)?)px/g) || []).map(parseFloat);
  const r = el.getBoundingClientRect();
  let spread = 0;
  for (let i = 3; i < px.length; i += 4) {
    if (!px[i - 1]) spread = Math.max(spread, px[i]);
  }
  const ring = spread * r.width / el.offsetWidth;
  const cuts = [];
  for (let p = el.parentElement; p; p = p.parentElement) {
    const cs = getComputedStyle(p);
    if (cs.overflowX === 'visible' && cs.overflowY === 'visible') continue;
    const q = p.getBoundingClientRect();
    const side = { left: q.left - (r.left - ring), right: r.right + ring - q.right, top: q.top - (r.top - ring), bottom: r.bottom + ring - q.bottom };
    for (const k of Object.keys(side)) if (side[k] > 0.5) cuts.push(`${String(p.className).split(' ')[0] || p.tagName}:${k} ${side[k].toFixed(1)} px`);
  }
  return { cls: String(el.className), text: (el.textContent || '').trim().slice(0, 40), ring, cuts,
    box: [r.left, r.top, r.right, r.bottom].map((v) => Math.round(v)) };
}

async function start(overrides = {}) {
  const b = await launch({ answers: { ...answers, ...overrides }, viewport: { width: 1920, height: 1080 }, staticDir: WWW,
    // the person chosen a moment ago: the app opens on Home, not Who's watching
    storage: { 'cs-tv:who': JSON.stringify({ user: USER, at: Date.now() }) } });
  await b.send('Page.navigate', { url: 'http://clearstream.test/static/index.html' });
  await b.waitFor(() => document.querySelector('.screen.active .card.is-focus'), { what: 'Home with a focused card' });
  await settle(b);
  return b;
}
// The page is still: no finite animation or transition runs, and the focused element's box and every scroll offset
// above it are the same two frames apart. A fixed sleep (450 ms for a 0.3 s slide) measured mid-slide when the
// machine was loaded (#186: E3 red once at load ~13, green on the rerun).
function still() {
  const el = document.querySelector('.screen.active .is-focus');
  const now = () => {
    const parts = [];
    if (el) { const r = el.getBoundingClientRect(); parts.push(r.left, r.top, r.width, r.height); }
    for (let p = el && el.parentElement; p; p = p.parentElement) parts.push(p.scrollLeft, p.scrollTop);
    parts.push(document.scrollingElement.scrollLeft, document.scrollingElement.scrollTop);
    return parts.join();
  };
  const moving = () => document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity);
  const before = now();
  return new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(!moving() && now() === before))));
}
const settle = (b) => b.waitFor(still, { what: 'the slide and the lift to settle' });
// One remote key, then the slide and the lift settle.
async function press(b, k, n = 1) {
  for (let i = 0; i < n; i++) await b.key(k);
  await settle(b);
}
async function check(b, seen, where) {
  const m = await b.evaluate(measure);
  assert.ok(m, `${where}: something has the focus`);
  seen.push(m);
  return m;
}
const cardsOnly = (seen, kind = /\bcard\b/) => seen.filter((m) => kind.test(m.cls));
function assertWhole(seen, where, kind) {
  const cards = cardsOnly(seen, kind);
  assert.ok(cards.length, `${where}: a card had the focus`);
  assert.ok(cards.every((m) => m.ring >= 6), `${where}: the focus ring is drawn (${cards.map((m) => m.ring)})`);
  const cut = cards.filter((m) => m.cuts.length);
  assert.deepEqual(cut.map((m) => `${m.text} [${m.box}] ${m.cuts.join(', ')}`), [], `${where}: every focused card is whole, ring included`);
}
async function toTab(b, tab) {
  await press(b, 'ArrowUp', 7);
  const order = ['home', 'search', 'films', 'series', 'mylist', 'settings'];
  for (let i = 0; i < 10; i++) {
    const at = await b.evaluate(() => document.querySelector('.screen.active .is-focus')?.getAttribute('data-tab') || null);
    if (at === tab) break;
    await press(b, !at || order.indexOf(at) < order.indexOf(tab) ? 'ArrowRight' : 'ArrowLeft');
  }
  await press(b, 'Enter');
}
async function noErrors(b) {
  assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
}

test('E1. Search: the card by the keyboard (left column), and every column and row after it, is whole with its ring', { skip }, async () => {
  const b = await start();
  try {
    await toTab(b, 'search');
    await b.waitFor(() => document.querySelectorAll('.search-right .card').length >= 12, { what: 'search results' });
    const seen = [];
    for (let i = 0; i < 10; i++) {
      await press(b, 'ArrowRight');
      const m = await check(b, seen, 'search');
      if (/\bcard\b/.test(m.cls)) break;
    }
    const first = cardsOnly(seen)[0];
    assert.ok(first, 'the right arrow from the keyboard reaches the results');
    assert.deepEqual(first.cuts, [], `the left column's card [${first.box}] is whole with its ring: ${first.cuts.join(', ')}`);
    for (let row = 0; row < 4; row++) {
      for (let i = 0; i < 4; i++) { await press(b, 'ArrowRight'); await check(b, seen, 'search'); }
      for (let i = 0; i < 4; i++) { await press(b, 'ArrowLeft'); await check(b, seen, 'search'); }
      await press(b, 'ArrowDown'); await check(b, seen, 'search');
    }
    assertWhole(seen, 'Search');
    await noErrors(b);
  } finally { await b.close(); }
});

test('E2. Home: each row\'s first card and the cards to its right are whole with their ring', { skip }, async () => {
  const b = await start();
  try {
    const seen = [];
    await check(b, seen, 'home');
    for (let row = 0; row < 3; row++) {
      for (let i = 0; i < 3; i++) { await press(b, 'ArrowRight'); await check(b, seen, 'home'); }
      await press(b, 'ArrowLeft', 3); await check(b, seen, 'home');
      await press(b, 'ArrowDown'); await check(b, seen, 'home');
    }
    assertWhole(seen, 'Home');
    await noErrors(b);
  } finally { await b.close(); }
});

for (const tab of ['films', 'series', 'mylist']) {
  test(`E3. ${tab}: the grid's first row, first and last columns, and the rows below are whole with their ring`, { skip }, async () => {
    const b = await start();
    try {
      await toTab(b, tab);
      await b.waitFor(() => document.querySelectorAll('.screen.active .cards-grid .card').length >= 8, { what: `the ${tab} grid` });
      const seen = [];
      await press(b, 'ArrowDown'); await check(b, seen, tab);
      for (let row = 0; row < 2; row++) {
        for (let i = 0; i < 7; i++) { await press(b, 'ArrowRight'); await check(b, seen, tab); }
        await press(b, 'ArrowDown'); await check(b, seen, tab);
        for (let i = 0; i < 7; i++) { await press(b, 'ArrowLeft'); await check(b, seen, tab); }
      }
      assertWhole(seen, tab);
      await noErrors(b);
    } finally { await b.close(); }
  });
}

test('E4. A series\' page: the episode rail\'s first episode and the ones to its right are whole with their ring', { skip }, async () => {
  const b = await start();
  try {
    await toTab(b, 'series');
    await b.waitFor(() => document.querySelectorAll('.screen.active .cards-grid .card').length >= 8, { what: 'the series grid' });
    await press(b, 'ArrowDown');
    await press(b, 'Enter');
    await b.waitFor(() => document.querySelectorAll('.screen.active .ep').length >= 3, { what: 'the episode rail' });
    await settle(b);
    const seen = [];
    for (let i = 0; i < 6; i++) {
      await press(b, 'ArrowDown');
      const m = await check(b, seen, 'episodes');
      if (/\bep\b/.test(m.cls)) break;
    }
    for (let i = 0; i < 2; i++) { await press(b, 'ArrowRight'); await check(b, seen, 'episodes'); }
    await press(b, 'ArrowLeft', 2); await check(b, seen, 'episodes');
    assertWhole(seen, 'Episodes', /\bep\b/);
    await noErrors(b);
  } finally { await b.close(); }
});

test('Subtitle timing stays visible after eight Down presses', { skip }, async () => {
  const { text } = require('../../../tests/sheet_browser.js');
  const source = require('node:fs').readFileSync(path.join(WWW, 'js/app.js'), 'utf8');
  // Just a paused fixture. Let openMenu choose the initial row, then use real remote events.
  const script = source.replace('    return P;', `
    window.openPausedSubs = () => {
      build();
      show("player", {});
      const subtitles = Array.from({ length: 8 }, (_, i) => ({ id: "e" + i, label: "English " + i }));
      s = { subtitles, sub: subtitles[0], subShift: 0, cues: [], media: { id: 1 } };
      openMenu("Subtitles");
    };
    return P;`);
  const b = await start({ '/static/js/app.js': text(script, 'application/javascript') });
  try {
    await b.evaluate(() => window.openPausedSubs());
    for (let i = 0; i < 8; i++) await b.key('ArrowDown');
    const row = await b.evaluate(measure);
    assert.match(row.text, /Earlier/);
    assert.deepEqual(row.cuts, [], 'the timing control and its focus ring must fit');
    await noErrors(b);
  } finally { await b.close(); }
});
