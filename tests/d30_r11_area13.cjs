'use strict';
// Round 11 area 13 (docs/UI.md "Round 11, area 13: every label readable on any poster"). UX pass 2 pixel-sampled the
// beta's labels on bright art: the line under Play 3.8:1, Director/Starring 3.4:1, a phone's Home chip 2.6:1, "See all"
// 3.1:1, the landscape hero's synopsis 1.55–3:1 (WCAG AA asks 4.5:1 of small text). Now the sheet's scrim reaches the
// line under Play, its art's glow is dimmed (a pale poster's glow was a pale grey under Director), the credits' labels
// are the second text colour, a phone hero's scrim is stronger, Home's chips have a solid backing, and a short landscape
// screen hides the hero's synopsis. (A shared text shadow was tried first: 2.6 → 2.7:1, so it isn't in.)
// Measured as the audit measured (its contrast.py): a screenshot of each label's box, the median pixel as its
// background and the 99.5th-percentile pixel as its text, over a pale stand-in for the brightest posters.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_r11_area13.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const zlib = require('node:zlib');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
// A pale, sunlit picture: sky to sand (the audit's bright art: a desert at noon, a pale poster).
const ART = `data:image/svg+xml,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><defs><linearGradient id="g" x2="0" y2="1">'
  + '<stop offset="0" stop-color="#e8eef2"/><stop offset="1" stop-color="#d9c9a8"/></linearGradient></defs><rect width="1280" height="720" fill="url(#g)"/></svg>')}`;
const FILM = { id: 'tt0000077', kind: 'movie', title: 'Bright Film', year: '2014', rating: '6.4', runtime: '103 min', description: 'A loner pursues the men who stole his car. Along the way he finds a rowan.',
  poster: ART, backdrop: ART, genres: ['Action', 'Drama'], cast: ['A Actor', 'B Actor'], directors: ['A Director'], country: '', episodes: [], trailer: null };
const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0, version: 'v1' };
const HOME = { hero: FILM, for_you: [FILM, { ...FILM, id: 'tt0000078' }], explore: [] };
// A row with "See all" (Ready to watch, from the library), right under the hero as Continue watching is on the beta.
const LIBRARY = { items: [{ title: { ...FILM, id: 'tt0000079' }, files: [{ id: 1 }], mtime: 0 }], total: 1, page: 1, page_size: 100 };
const PHONE = { '/api/entertainment/recommendations': HOME, '/api/library': LIBRARY };

// PNG (8-bit RGBA or RGB, no interlace, as Chrome writes it) to rows of pixels.
function pixels(png) {
  let at = 8, w = 0, hgt = 0, ch = 4; const idat = [];
  while (at < png.length) {
    const len = png.readUInt32BE(at), type = png.toString('ascii', at + 4, at + 8), data = png.subarray(at + 8, at + 8 + len);
    if (type === 'IHDR') { w = data.readUInt32BE(0); hgt = data.readUInt32BE(4); ch = data[9] === 6 ? 4 : 3; }
    if (type === 'IDAT') idat.push(data);
    at += 12 + len;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat)), stride = w * ch, out = Buffer.alloc(stride * hgt);
  for (let y = 0; y < hgt; y++) {
    const f = raw[y * (stride + 1)], row = raw.subarray(y * (stride + 1) + 1, (y + 1) * (stride + 1));
    for (let x = 0; x < stride; x++) {
      const a = x >= ch ? out[y * stride + x - ch] : 0, b = y ? out[(y - 1) * stride + x] : 0, c = x >= ch && y ? out[(y - 1) * stride + x - ch] : 0;
      const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
      out[y * stride + x] = (row[x] + [0, a, b, (a + b) >> 1, pa <= pb && pa <= pc ? a : pb <= pc ? b : c][f]) & 255;
    }
  }
  const list = [];
  for (let i = 0; i < out.length; i += ch) list.push([out[i], out[i + 1], out[i + 2]]);
  return list;
}
const lum = (c) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2]); };
async function contrast(b, selector) {
  const box = await b.evaluate((sel) => {
    const el = [...document.querySelectorAll(sel)].find((n) => n.offsetParent && n.getBoundingClientRect().width);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height, scale: 1 };
  }, selector);
  if (!box) return null;
  const { data } = await b.send('Page.captureScreenshot', { format: 'png', clip: box });
  const p = pixels(Buffer.from(data, 'base64')).map(lum).sort((x, y) => x - y);
  return Math.round(((p[Math.floor(p.length * 0.995)] + 0.05) / (p[p.length >> 1] + 0.05)) * 10) / 10;
}
// The cold-launch canvas paints above Home without appearing in getAnimations().
const settled = () => !document.querySelector('#boot, body > canvas[aria-hidden="true"]') && !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity)
  && [...document.images].every((i) => i.complete);

test('area 13: the title sheet\'s labels on bright art are ≥4.5:1 (laptop)', { skip }, async () => {
  const b = await launch({ answers: { [`/api/entertainment/title/movie/${FILM.id}`]: FILM, [`/api/entertainment/availability/movie/${FILM.id}`]: NOTHING } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog .play-hint:not([hidden])') && document.querySelector('#title-dialog .title-art.is-loaded'), { what: 'the sheet with its art' });
    await b.waitFor(settled, { what: 'settled' });
    const got = {};
    for (const [name, sel] of [['line under Play', '#title-dialog .play-hint'], ['Director label', '#title-dialog .credits dt'], ['tagline', '#title-dialog .title-tagline']])
      got[name] = await contrast(b, sel);
    for (const [name, ratio] of Object.entries(got)) assert.ok(ratio >= 4.5, `${name} ${ratio}:1 (all: ${JSON.stringify(got)})`);
  } finally {
    await b.close();
  }
});

// Guard (passes before and after): on dark art the title and the line under Play stay as clear as the audit found
// them (9.5–10:1), so the stronger scrim changes nothing there worth seeing.
test('area 13 guard: dark art keeps its clear labels', { skip }, async () => {
  const dark = `data:image/svg+xml,${encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720"><rect width="1280" height="720" fill="#1d2630"/></svg>')}`;
  const film = { ...FILM, poster: dark, backdrop: dark };
  const b = await launch({ answers: { [`/api/entertainment/title/movie/${FILM.id}`]: film, [`/api/entertainment/availability/movie/${FILM.id}`]: NOTHING } });
  try {
    await b.open(`#/title/movie/${FILM.id}`);
    await b.waitFor(() => document.querySelector('#title-dialog .play-hint:not([hidden])') && document.querySelector('#title-dialog .title-art.is-loaded'), { what: 'the sheet with its art' });
    await b.waitFor(settled, { what: 'settled' });
    assert.ok(await contrast(b, '#title-dialog .play-hint') >= 7, 'the line under Play');
    assert.ok(await contrast(b, '#title-dialog-heading') >= 9.5, 'the title');
  } finally {
    await b.close();
  }
});

test('area 13: a phone\'s Home over a pale poster: chips, "See all" and the genre line are ≥4.5:1', { skip }, async () => {
  const b = await launch({ answers: PHONE, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.hero-art.is-loaded') && document.querySelector('.home-chips .chip') && document.querySelector('.shelf-link'), { what: 'Home with its hero' });
    await b.waitFor(settled, { what: 'settled' });
    const got = {};
    for (const [name, sel] of [['chip', '.home-chips .chip'], ['See all', '.shelf-link'], ['genre line', '.hero-genres']]) got[name] = await contrast(b, sel);
    for (const [name, ratio] of Object.entries(got)) assert.ok(ratio === null || ratio >= 4.5, `${name} ${ratio}:1 (all: ${JSON.stringify(got)})`);
    assert.ok(got.chip !== null && got['See all'] !== null, 'the chips and See all were measured');
  } finally {
    await b.close();
  }
});

test('area 13: a phone on its side (844x390): no synopsis over the art, and the first row peeks in', { skip }, async () => {
  const b = await launch({ answers: PHONE, viewport: { width: 844, height: 390 }, mobile: true });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.hero-art.is-loaded') && document.querySelector('.shelf h2'), { what: 'Home with its hero' });
    await b.waitFor(settled, { what: 'settled' });
    const seen = await b.evaluate(() => ({ desc: !!document.querySelector('.hero-desc')?.offsetParent, row: Math.round(document.querySelector('.shelf h2').getBoundingClientRect().top) }));
    assert.equal(seen.desc, false, 'before: the synopsis ran onto bright art at 1.55–3:1');
    assert.ok(seen.row < 390, `the first row's heading peeks in (top ${seen.row} of 390)`);
  } finally {
    await b.close();
  }
});
