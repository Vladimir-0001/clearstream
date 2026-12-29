'use strict';
// Day 34: the grain arrives gradually (docs/UI.md "Day 34: no seam under the hero"). The desktop hero's art and its fade to
// the page hide the canvas's grain, so on Home the grain used to switch on in one line under the hero (the desk's
// screenshot: a hard edge at y 558, just above "For you"). This renders Home in real Chrome on a very dark picture, takes a
// real screenshot, and measures the grain itself (a pixel's luminance minus the mean of its 9x9 neighbourhood, its spread
// over bands of rows) down a column free of words and cards: it fails on a step, not on a source pattern.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_grain_seam.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const zlib = require('node:zlib');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
// A very dark picture with a warm glow, as the desk's screenshot: the hardest case for a seam to hide in.
const ART = `data:image/svg+xml,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><defs>'
  + '<radialGradient id="o" cx=".7" cy=".25" r=".5"><stop offset="0" stop-color="#9a6a3a"/><stop offset="1" stop-color="#9a6a3a" stop-opacity="0"/></radialGradient>'
  + '<linearGradient id="g" x2="0" y2="1"><stop offset="0" stop-color="#1a2230"/><stop offset="1" stop-color="#0c1018"/></linearGradient></defs>'
  + '<rect width="1280" height="720" fill="url(#g)"/><rect width="1280" height="720" fill="url(#o)"/></svg>')}`;
const FILM = { id: 'tt0000077', kind: 'movie', title: 'The Matrix', year: '1999', rating: '8.7', runtime: '136 min', description: 'A hacker learns the truth about his world.',
  poster: ART, backdrop: ART, genres: ['Sci-Fi'], cast: [], directors: [], country: '', episodes: [], trailer: null };
const HOME = { hero: FILM, for_you: [FILM, { ...FILM, id: 'tt0000078' }, { ...FILM, id: 'tt0000079' }], explore: [] };
const ANSWERS = { '/api/entertainment/recommendations': HOME, '/api/library': { items: [], total: 0, page: 1, page_size: 100 } };

// PNG (8-bit RGB or RGBA, no interlace, as Chrome writes it) to luminance.
function luminance(png) {
  let at = 8, w = 0, h = 0, ch = 4; const idat = [];
  while (at < png.length) {
    const n = png.readUInt32BE(at), type = png.toString('ascii', at + 4, at + 8);
    if (type === 'IHDR') { w = png.readUInt32BE(at + 8); h = png.readUInt32BE(at + 12); ch = png[at + 17] === 2 ? 3 : 4; }
    if (type === 'IDAT') idat.push(png.subarray(at + 8, at + 8 + n));
    at += 12 + n;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat)), stride = w * ch, out = Buffer.alloc(h * stride);
  for (let y = 0; y < h; y++) {
    const f = raw[y * (stride + 1)];
    for (let x = 0; x < stride; x++) {
      const v = raw[y * (stride + 1) + 1 + x], a = x >= ch ? out[y * stride + x - ch] : 0, b = y ? out[(y - 1) * stride + x] : 0,
        c = x >= ch && y ? out[(y - 1) * stride + x - ch] : 0;
      const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
      out[y * stride + x] = (v + [0, a, b, (a + b) >> 1, pa <= pb && pa <= pc ? a : pb <= pc ? b : c][f]) & 255;
    }
  }
  const lum = new Float64Array(w * h);
  for (let i = 0; i < w * h; i++) lum[i] = 0.2126 * out[i * ch] + 0.7152 * out[i * ch + 1] + 0.0722 * out[i * ch + 2];
  return { w, h, lum };
}
// The grain's spread (levels) per `band` rows over columns x0..x1: a pixel minus the mean of its 9x9 neighbourhood.
function spread({ w, h, lum }, x0, x1, y0, y1, band = 12) {
  const out = [];
  for (let top = y0; top + band <= y1; top += band) {
    let s = 0, s2 = 0, n = 0;
    for (let y = top; y < top + band; y++) for (let x = x0; x < x1; x++) {
      let m = 0, c = 0;
      for (let j = -4; j <= 4; j++) for (let i = -4; i <= 4; i++) {
        const yy = y + j, xx = x + i;
        if (yy >= 0 && yy < h && xx >= 0 && xx < w) { m += lum[yy * w + xx]; c++; }
      }
      const r = lum[y * w + x] - m / c; s += r; s2 += r * r; n++;
    }
    out.push({ y: top, std: Math.sqrt(s2 / n - (s / n) ** 2) });
  }
  return out;
}

async function home(viewport, mobile, extra = {}) {
  const b = await launch({ answers: { ...ANSWERS, ...extra }, viewport, mobile });
  await b.open('#/home');
  // Capture the page after the cold-launch canvas and boot screen have left.
  await b.waitFor(() => !document.querySelector('#boot, body > canvas[aria-hidden="true"]'), { what: 'launch overlay gone' });
  await b.waitFor(() => document.querySelector('.hero-art.is-loaded'), { what: 'the hero with its art' });
  await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'settled' });
  return b;
}
const shot = async (b) => luminance(Buffer.from((await b.send('Page.captureScreenshot', { format: 'png' })).data, 'base64'));

test('Home, laptop: the grain arrives with the art\'s dissolve, with no step under the hero', { skip }, async () => {
  const b = await home({ width: 1440, height: 900 }, false);
  try {
    const bottom = await b.evaluate(() => Math.round(document.querySelector('.hero').getBoundingClientRect().bottom));
    const img = await shot(b);
    // Right-hand columns: no word, no card (the cards are on the left), from well inside the hero to the row's heading.
    const bands = spread(img, 760, 1380, bottom - 240, bottom + 60);
    const std = bands.map((r) => r.std);
    const steps = std.slice(1).map((v, i) => Math.abs(v - std[i]));
    assert.ok(Math.max(...steps) <= 0.8, `a step of ${Math.max(...steps).toFixed(2)} levels between neighbouring bands: ${bands.map((r) => `${r.y}:${r.std.toFixed(2)}`).join(' ')}`);
    const above = std[std.findIndex((_, i) => bands[i].y + 12 > bottom - 12) - 1];
    const below = std[std.length - 1];
    assert.ok(below > 2.4, `the ground below the hero carries grain (${below.toFixed(2)})`);
    assert.ok(above > 0.75 * below, `the hero's last band carries nearly as much (${above.toFixed(2)} against ${below.toFixed(2)})`);
    // Never over a word: the grain layer sits under the hero's content.
    const z = await b.evaluate(() => ({
      layer: getComputedStyle(document.querySelector('.hero'), '::after').zIndex,
      content: getComputedStyle(document.querySelector('.hero-content')).zIndex,
      events: getComputedStyle(document.querySelector('.hero'), '::after').pointerEvents,
    }));
    assert.deepEqual(z, { layer: '0', content: '1', events: 'none' });
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('Home, phone: the grain also arrives by degrees under the hero\'s glow', { skip }, async () => {
  const b = await home({ width: 390, height: 844 }, true);
  try {
    const img = await shot(b);
    // The right margin (no word, no button — past .hero-info's right edge at x=370, above the shelf cards at y=531).
    const bands = spread(img, 372, 388, 180, 516);
    const std = bands.map((r) => r.std);
    const steps = std.slice(1).map((v, i) => Math.abs(v - std[i]));
    assert.ok(Math.max(...steps) <= 1.0, `a step of ${Math.max(...steps).toFixed(2)} levels: ${bands.map((r) => `${r.y}:${r.std.toFixed(2)}`).join(' ')}`);
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('the tile is fetched once, early, at low priority (the preload and the style share one URL)', { skip }, async () => {
  const tile = fs.readFileSync('app/static/grain.png');
  const b = await home({ width: 1280, height: 800 }, false, { '/static/grain.png': () => text(tile, 'image/png') });
  try {
    const link = await b.evaluate(() => {
      const l = document.querySelector('link[rel=preload][as=image]');
      return l && { href: l.getAttribute('href'), priority: l.getAttribute('fetchpriority') };
    });
    assert.deepEqual(link, { href: '/static/grain.png', priority: 'low' });
    const root = await b.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--grain').trim());
    assert.equal(root, 'url("/static/grain.png")', 'the style asks for the same URL the preload does');
    const asked = (await b.evaluate(() => performance.getEntriesByType('resource').filter((e) => /grain\.png/.test(e.name)).length));
    assert.equal(asked, 1, 'one fetch, not a preload and a second request');
  } finally { await b.close(); }
});

// Day 33 tidy 2 (#455 nits): the first-run hero is the setup panel, not a picture, so it has no art for the grain to ride on;
// and with more contrast asked for the tile is not fetched at all (--grain is none, nothing would draw it).
const SETUP = { title: 'Watch something free, right now', text: 'Public-domain films play straight away.', actions: [{ label: 'Play', href: '#/title/movie/tt1254207' }] };

test('Home, laptop, first run: the setup panel gets no grain layer', { skip }, async () => {
  const b = await launch({ answers: { ...ANSWERS, '/api/entertainment/recommendations': { hero: null, setup: SETUP, for_you: [], explore: [] } }, viewport: { width: 1440, height: 900 } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.hero.is-setup'), { what: 'the setup hero' });
    const layer = await b.evaluate(() => getComputedStyle(document.querySelector('.hero.is-setup'), '::after').content);
    assert.equal(layer, 'none', `the first-run panel has a grain layer (::after content ${layer})`);
  } finally { await b.close(); }
});

test('with more contrast asked for, the grain tile is not fetched', { skip }, async () => {
  const tile = fs.readFileSync('app/static/grain.png');
  const b = await launch({ answers: { ...ANSWERS, '/static/grain.png': () => text(tile, 'image/png') }, viewport: { width: 1280, height: 800 } });
  try {
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-contrast', value: 'more' }] });
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.hero-art.is-loaded'), { what: 'the hero with its art' });
    const asked = await b.evaluate(() => performance.getEntriesByType('resource').filter((e) => /grain\.png/.test(e.name)).length);
    assert.equal(asked, 0, 'the tile was fetched although --grain is none');
  } finally { await b.close(); }
});
