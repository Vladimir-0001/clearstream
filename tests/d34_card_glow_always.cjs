'use strict';
// Day 34 P0 (the owner, on the live site: "it still intermittently doesn't work on some title card"): docs/UI.md "Day 34:
// a glow that always answers". The glow keyed on the server's `tint`, and a card with none (a poster not read yet: 37% of
// the live library's first 500 cards) had no glow at all. Every card now answers: this renders Home and Movies in real
// Chrome, hovers EVERY card, scrolled into view, and asserts a visible glow on each: normal tints, no tint, and the
// calmed near-black corners of a Casino. It compares a screenshot with the pointer away to one with it on the card: the
// bloom has to be painted in the gap above the poster. A card with no tint also reads its own poster once (the art
// route, 8x12) and glows in that poster's colours, without asking again on the next hover.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_card_glow_always.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const zlib = require('node:zlib');
const { launch, chrome, text, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const art = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
// What the server sends for each kind of poster: a lit one, none yet (not read, or no usable colour), and a Casino's
// dark grey corners after app/arttint.py calm() made them a faint warm white.
const KINDS = ['e0802a-d03080-3080e0-30c070', '', '8c857d-635a54-807972-746d66', '3050a0-6040a0-203070-402080'];
const film = (n) => ({ id: `tt${String(n).padStart(7, '0')}`, kind: 'movie', title: `Film ${n}`, year: '1999', rating: '8.0', runtime: '100 min',
  description: 'A film.', poster: art('#1a1a1c'), backdrop: art('#1a1a1c'), genres: [], cast: [], directors: [], country: '', episodes: [], trailer: null,
  ...(KINDS[n % 4] ? { tint: KINDS[n % 4] } : {}) });
const films = (from, n) => Array.from({ length: n }, (_, i) => film(from + i));
const MOUSE = ['--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4'];
const ANSWERS = { '/api/entertainment/recommendations': { hero: film(77), for_you: films(100, 6), explore: films(200, 6) },
  '/api/library': { items: [], total: 0, page: 1, page_size: 100 },
  '/api/entertainment/catalog': { items: films(300, 26), has_more: false, total: 26, total_exact: true, errors: [], corrected: null } };
const CARDS = '#home-shelves .rail .card, #browse-grid .card';
const settled = (b) => b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'the page settled' });
const move = (b, x, y) => b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y });

async function decode(b, data) { // the mean brightness of a rectangle of a screenshot, in CSS pixels
  return (x0, y0, x1, y1) => b.evaluate(async (d, a) => {
    const img = new Image(); img.src = `data:image/png;base64,${d}`; await img.decode();
    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
    const g = c.getContext('2d'); g.drawImage(img, 0, 0);
    const k = devicePixelRatio, px = g.getImageData(Math.round(a[0] * k), Math.round(a[1] * k), Math.round((a[2] - a[0]) * k), Math.round((a[3] - a[1]) * k)).data;
    let s = 0; for (let i = 0; i < px.length; i += 4) s += (px[i] + px[i + 1] + px[i + 2]) / 3;
    return s / (px.length / 4);
  }, data, [x0, y0, x1, y1]);
}

async function everyCard(b, page) {
  await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card, #browse-grid .card').length >= 12, { what: 'the cards' });
  await settled(b);
  const n = await b.evaluate((sel) => document.querySelectorAll(sel).length, CARDS);
  const dark = [];
  for (let i = 0; i < n; i++) {
    const at = await b.evaluate(async (sel, i) => {
      const card = document.querySelectorAll(sel)[i];
      card.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
      for (let k = 0; k < 4; k++) await new Promise((r) => requestAnimationFrame(r));
      const r = card.querySelector('.poster').getBoundingClientRect();
      return { x: r.x + r.width / 2, y: r.y + r.height / 2, top: r.top, l: r.left, r: r.right, title: card.getAttribute('aria-label') };
    }, CARDS, i);
    await move(b, 2, 2);
    await b.waitFor((sel) => ![...document.querySelectorAll(sel)].some((c) => getComputedStyle(c, '::before').content !== 'none' && getComputedStyle(c, '::before').display !== 'none') && !document.getAnimations().some((a) => a.playState === 'running'), { what: 'at rest' }, CARDS);
    const rest = await b.send('Page.captureScreenshot', { format: 'png' });
    await move(b, at.x, at.y);
    await b.waitFor((sel, i) => Number(getComputedStyle(document.querySelectorAll(sel)[i], '::before').opacity) > 0.75, { what: `${page}: the glow on ${at.title}` }, CARDS, i);
    await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running'), { what: 'the lift settled' });
    const lit = await b.send('Page.captureScreenshot', { format: 'png' });
    const s = await b.evaluate((sel, i) => {
      const card = document.querySelectorAll(sel)[i], s = getComputedStyle(card, '::before');
      return { display: s.content === 'none' ? 'none' : s.display, opacity: Number(s.opacity), shadow: s.boxShadow, cls: card.className };
    }, CARDS, i);
    assert.match(s.cls, /has-tint/, `${page}: ${at.title} has a glow`);
    assert.equal(s.display, 'block', `${page}: ${at.title}: the glow is shown`);
    const colours = [...s.shadow.matchAll(/rgb\((\d+), (\d+), (\d+)\)/g)].map((m) => Math.max(+m[1], +m[2], +m[3]));
    assert.equal(colours.length, 4, `${page}: ${at.title}: four corners`);
    assert.ok(colours.reduce((a, c) => a + c, 0) / 4 >= 100, `${page}: ${at.title}: the corners are lit, not grey mud or black (${colours})`);
    const above = (await decode(b, lit.data))(at.l, at.top - 22, at.r, at.top - 4), was = (await decode(b, rest.data))(at.l, at.top - 22, at.r, at.top - 4);
    const [a1, a0] = [await above, await was];
    assert.ok(a1 - a0 > 1.5, `${page}: ${at.title}: the gap above the poster is lit (${a0.toFixed(1)} -> ${a1.toFixed(1)})`);
    dark.push(a1 - a0);
  }
  assert.ok(n >= 12 && dark.length === n, `${page}: every one of the ${n} cards was checked`);
}

for (const [page, route] of [['Home', '#/home'], ['Movies', '#/movies']]) {
  test(`${page}: every card glows when hovered, whether or not the server has its tint`, { skip }, async () => {
    const b = await launch({ answers: ANSWERS, viewport: { width: 1440, height: 900 }, args: MOUSE });
    try {
      await b.open(route);
      await everyCard(b, page);
      assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
    } finally { await b.close(); }
  });
}

// A flat PNG of one colour, as the art route would answer a poster.
function png(w, h, [r, g, bl]) {
  const crc = (buf) => { let c = ~0; for (const x of buf) { c ^= x; for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (0xedb88320 & -(c & 1)); } return ~c >>> 0; };
  const chunk = (type, data) => { const body = Buffer.concat([Buffer.from(type), data]), out = Buffer.alloc(body.length + 8); out.writeUInt32BE(data.length, 0); body.copy(out, 4); out.writeUInt32BE(crc(body), body.length + 4); return out; };
  const head = Buffer.alloc(13); head.writeUInt32BE(w, 0); head.writeUInt32BE(h, 4); head[8] = 8; head[9] = 2;
  const row = Buffer.concat([Buffer.from([0]), Buffer.from(Array.from({ length: w }, () => [r, g, bl]).flat())]);
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', head), chunk('IDAT', zlib.deflateSync(Buffer.concat(Array.from({ length: h }, () => row)))), chunk('IEND', Buffer.alloc(0))]);
}

test('a card with no tint reads its own poster once on hover and glows in that poster\'s colours', { skip }, async () => {
  const mk = (n, poster) => ({ ...film(n), poster, tint: undefined });
  const row = [mk(401, 'https://image.tmdb.org/t/p/w342/red.jpg'), mk(402, 'https://image.tmdb.org/t/p/w342/gone.jpg'), mk(403, 'https://image.tmdb.org/t/p/w342/red.jpg'), mk(404, 'https://image.tmdb.org/t/p/w342/red.jpg')];
  const answers = { ...ANSWERS, '/api/entertainment/recommendations': { hero: film(77), for_you: row, explore: [] },
    '/api/entertainment/art': (req) => (req.query.includes('red.jpg') ? text(png(60, 90, [200, 40, 40]), 'image/png') : reply(404, { detail: 'no' })) };
  const b = await launch({ answers, viewport: { width: 1440, height: 900 }, args: MOUSE });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card').length >= 4, { what: 'the cards' });
    await settled(b);
    const colours = (i) => b.evaluate((i) => [0, 1, 2, 3].map((k) => document.querySelectorAll('#home-shelves .rail .card')[i].style.getPropertyValue(`--c${k}`)), i);
    const NEUTRAL = ['#8c857d', '#8c857d', '#8c857d', '#8c857d'];
    assert.deepEqual(await colours(0), NEUTRAL, 'at rest: the neutral glow, no request yet');
    // Day 38: the cards' own pictures come through the art route too (w=1280); the glow's read is its w=185 one.
    const reads = () => b.requests.filter((r) => r.path === '/api/entertainment/art' && new URLSearchParams(r.query).get('w') === '185');
    assert.deepEqual(reads(), [], 'scrolling past and loading never reads a poster');
    const over = async (i) => { const p = await b.evaluate((i) => { const r = document.querySelectorAll('#home-shelves .rail .card')[i].querySelector('.poster').getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; }, i); await move(b, p.x, p.y); };
    const frames = (n) => b.evaluate((n) => new Promise((done) => { const tick = (k) => (k ? requestAnimationFrame(() => tick(k - 1)) : done()); tick(n); }), n);
    const arts = () => reads().length;
    await b.evaluate(() => { for (const type of ['pointerenter', 'pointerdown']) document.querySelectorAll('#home-shelves .rail .card')[0].dispatchEvent(new PointerEvent(type, { pointerType: 'touch', bubbles: true })); });
    await frames(30); // a finger's press opens the sheet or starts Get & play: no module load, no poster read on that path
    assert.equal(arts(), 0, 'a touch (a finger passing, or pressing) reads nothing');
    assert.deepEqual(await colours(0), NEUTRAL);
    await over(0);
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card')[0].style.getPropertyValue('--c0') !== '#8c857d', { what: 'its own colours' });
    for (const c of await colours(0)) {
      const [r, g, bl] = [1, 3, 5].map((k) => parseInt(c.slice(k, k + 2), 16));
      assert.ok(r > g + 40 && r > bl + 40, `a red poster glows red (${c})`);
    }
    await move(b, 2, 2); await over(0);
    await over(2); // the same poster on another card: from the page's memory, no second request
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card')[2].style.getPropertyValue('--c0') !== '#8c857d', { what: 'the same colours from memory' });
    assert.equal(arts(), 1, 'one read per poster');
    await over(1); // a poster the route cannot give: it stays neutral and the glow still shows
    for (let i = 0; i < 100 && arts() < 2; i++) await frames(5); // it asks, is told no, and keeps the neutral glow
    assert.equal(arts(), 2, 'it asked once more, for the poster it had not read');
    await frames(30); // the answer has come
    await move(b, 2, 2); await over(1); await frames(30);
    assert.equal(arts(), 2, 'a poster it could not read is not asked for again on the next hover');
    assert.deepEqual(await colours(1), NEUTRAL);
    assert.equal(await b.evaluate(() => getComputedStyle(document.querySelectorAll('#home-shelves .rail .card')[1], '::before').display), 'block');
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});
