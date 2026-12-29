'use strict';
// Day 34: the glass top bar (docs/UI.md "Day 34: the glass top bar"). On a portrait phone the top bar is a dark tint gradient
// (no texture) and, on iOS/WebKit only, a real backdrop blur over the bar strip; the art shows through it, Home's chips float under it and tuck away on the
// way down and come back on the way up, and the hero's art runs up under both. This renders Home in real Chrome and asserts
// on computed style, real screenshot pixels and geometry, never on source text: the blur and its fallback, content visible
// under the bar, the contrast of the marks over the brightest art, the chips' collapse and restore, reduced motion, no
// layout shift, every tap target, laptops and phone landscape unchanged, and no console error.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d34_topbar.cjs   (CS_STATIC_DIR=<other app/static> for a before-run)
const test = require('node:test');
const assert = require('node:assert/strict');
const zlib = require('node:zlib');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const svg = (w, h, body) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}">${body}</svg>`)}`;
const flat = (c, w = 780, h = 1100) => svg(w, h, `<rect width="${w}" height="${h}" fill="${c}"/>`);
const film = (n, backdrop, poster) => ({ id: `tt00000${n}`, kind: 'movie', title: `Film ${n}`, year: '1999', rating: '8.0', runtime: '100 min',
  description: 'A film.', poster: poster || flat('#ffffff', 300, 450), backdrop, genres: ['Drama', 'Comedy'], cast: [], directors: [], country: '', episodes: [], trailer: null });
const answers = (art) => ({
  '/api/entertainment/recommendations': { hero: film(77, art), for_you: [10, 11, 12, 13, 14, 15].map((n) => film(n, null)), explore: [20, 21, 22, 23, 24, 25].map((n) => film(n, null)) },
  '/api/library': { items: [], total: 0, page: 1, page_size: 100 },
});
const YELLOW = flat('#ffe228'), WHITE = flat('#ffffff'), DARK = flat('#10161e');

// PNG (8-bit RGB or RGBA, no interlace, as Chrome writes it) to RGB.
function decode(png) {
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
  return { w, h, at: (x, y) => [out[y * stride + x * ch], out[y * stride + x * ch + 1], out[y * stride + x * ch + 2]] };
}
const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
const lum = ([r, g, b]) => 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
const ratio = (a, b) => { const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x); return (hi + 0.05) / (lo + 0.05); };
const parse = (css) => css.match(/[\d.]+/g).slice(0, 3).map(Number);
const shot = async (b) => decode(Buffer.from((await b.send('Page.captureScreenshot', { format: 'png' })).data, 'base64'));

const PHONE = { width: 390, height: 844 };
// The blur is drawn only where `(-webkit-touch-callout: none)` holds (iOS/WebKit). Chrome does not match it, so a test of the
// blur serves a copy of app/static whose styles.css has that one condition swapped for plain backdrop-filter support.
const IOS_COND = '@supports ((-webkit-backdrop-filter: blur(1px)) and (-webkit-touch-callout: none))';
let iosDir;
function ios() {
  if (iosDir) return iosDir;
  const src = path.join(__dirname, '..', 'app', 'static');
  iosDir = fs.mkdtempSync(path.join(os.tmpdir(), 'd34-ios-'));
  for (const name of fs.readdirSync(src)) if (name !== 'styles.css') fs.symlinkSync(path.join(src, name), path.join(iosDir, name));
  const css = fs.readFileSync(path.join(src, 'styles.css'), 'utf8');
  assert.ok(css.includes(IOS_COND), 'the iOS-only @supports block is there');
  fs.writeFileSync(path.join(iosDir, 'styles.css'), css.replace(IOS_COND, '@supports (backdrop-filter: blur(1px))'));
  return iosDir;
}
test.after(() => { if (iosDir) fs.rmSync(iosDir, { recursive: true, force: true }); });
async function home(art = YELLOW, viewport = PHONE, mobile = true, onIos = false) {
  const b = await launch({ answers: answers(art), viewport, mobile, staticDir: onIos ? ios() : undefined });
  await b.open('#/home');
  // Capture the page after the cold-launch canvas and boot screen have left.
  await b.waitFor(() => !document.querySelector('#boot, body > canvas[aria-hidden="true"]'), { what: 'launch overlay gone' });
  await b.waitFor(() => document.querySelector('.hero-art.is-loaded') && document.querySelectorAll('#home-shelves .rail .card').length >= 6, { what: 'Home with its art' });
  await settled(b);
  return b;
}
// The canned Home is short; room below lets a poster scroll all the way up under the bar (test-only padding at the foot).
const tall = (b) => b.evaluate(() => { document.querySelector('.home-rows').style.paddingBottom = '1400px'; });
const settled = (b) => b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity), { what: 'settled' });
// A finger-like scroll in small steps, a frame apart, so the page sees real deltas and directions.
const drive = (b, to, step = 24) => b.evaluate(async (to, step) => {
  const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  let y = scrollY; const dir = Math.sign(to - y);
  while (Math.abs(to - y) > step) { y += dir * step; scrollTo(0, y); await frame(); }
  scrollTo(0, to); await frame();
}, to, step);
const compact = (b) => b.evaluate(() => document.body.classList.contains('bar-min'));
const chipsState = (b) => b.evaluate(() => { const s = getComputedStyle(document.querySelector('.home-chips')); return { opacity: Number(s.opacity), visibility: s.visibility }; });
const layer = (b, which) => b.evaluate((w) => { const s = getComputedStyle(document.querySelector('#appbar'), w); return { content: s.content, display: s.display, opacity: Number(s.opacity), visibility: s.visibility,
  filter: s.backdropFilter || s.webkitBackdropFilter, bg: s.backgroundImage, mask: s.maskImage || s.webkitMaskImage, z: s.zIndex, events: s.pointerEvents, height: s.height }; }, which);
const bar = (b) => b.evaluate(() => { const s = getComputedStyle(document.querySelector('#appbar')); return { bg: s.backgroundColor, bgImage: s.backgroundImage, border: s.borderBottomColor, h: document.querySelector('#appbar').getBoundingClientRect().height }; });

test('on a phone the bar is a tint gradient with no blur layer outside iOS, and its background and edge are gone', { skip }, async () => {
  const b = await home();
  try {
    await drive(b, 120);
    await b.waitFor(() => document.querySelector('#appbar').classList.contains('is-scrolled'), { what: 'scrolled' });
    await settled(b);
    const band = await layer(b, '::before');
    assert.equal(band.visibility, 'visible', 'once content is under the bar, the dark band is on');
    assert.match(band.bg, /linear-gradient/, 'a near-opaque dark band, not a filter');
    assert.equal(band.filter, 'none', 'no blur where the blur is not real: no filter is ever drawn');
    assert.equal(band.events, 'none');
    const tint = await layer(b, '::after');
    assert.match(tint.bg, /linear-gradient/, 'the dark tint gradient');
    assert.equal(tint.filter, 'none', 'the tint is no filter');
    assert.equal(tint.events, 'none');
    const s = await bar(b);
    assert.equal(s.bg, 'rgba(0, 0, 0, 0)', `the bar itself is clear (${s.bg}), so it is not a black band`);
    assert.equal(s.bgImage, 'none', 'no texture, no dither on the bar');
    assert.equal(s.border, 'rgba(0, 0, 0, 0)', 'no hard edge line');
    const pads = await b.evaluate(() => ({ safe: getComputedStyle(document.documentElement).getPropertyValue('--safe-top').trim(), scroll: getComputedStyle(document.documentElement).scrollPaddingTop }));
    assert.ok(pads.safe, '--safe-top is defined without any @supports');
    assert.equal(pads.scroll, '108px', "a jump to an anchor lands below the bar and Home's chips (56 + 52), not under them");
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('on iOS/WebKit the bar strip alone is a real blur, shown once content is under it, with no mask and no layout cost', { skip }, async () => {
  const b = await home(YELLOW, PHONE, true, true);
  try {
    const rest = await layer(b, '::before');
    assert.equal(rest.visibility, 'hidden', 'at rest the art is still: no filter is drawn and the hero shows through the tint');
    await drive(b, 120);
    await b.waitFor(() => document.querySelector('#appbar').classList.contains('is-scrolled'), { what: 'scrolled' });
    await settled(b);
    const blur = await layer(b, '::before');
    assert.match(blur.filter, /blur\(14px\)/, `a real backdrop blur (${blur.filter})`);
    assert.match(blur.filter, /saturate\(1\.6\)/);
    assert.equal(blur.visibility, 'visible');
    assert.equal(blur.opacity, 1);
    assert.equal(blur.height, '56px', `the blur is the bar strip only, not the chips under it (${blur.height})`);
    assert.ok(!blur.mask || blur.mask === 'none', `no mask: a mask made the compositor pay twice (${blur.mask})`);
    assert.equal(blur.events, 'none');
    assert.equal(blur.z, '-2');
    // The chips are never blurred: nothing on or under them carries a backdrop filter.
    const chipFilters = await b.evaluate(() => { const out = []; for (let e = document.querySelector('.home-chips'); e; e = e.parentElement) { const s = getComputedStyle(e); if ((s.backdropFilter || s.webkitBackdropFilter || 'none') !== 'none') out.push(e.className); } return out; });
    assert.deepEqual(chipFilters, []);
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('Batch B2: the chips sit cleanly under the glass bar and above the hero art so faces are never covered; hero art is bright', { skip }, async () => {
  const b = await home(YELLOW);
  try {
    const geo = await b.evaluate(() => { const r = (s) => { const e = document.querySelector(s).getBoundingClientRect(); return { top: e.top, bottom: e.bottom }; };
      return { hero: r('#home-hero'), chips: r('.home-chips'), bar: r('#appbar') }; });
    assert.ok(geo.chips.top >= geo.bar.bottom - 1 && geo.chips.top <= geo.bar.bottom + 1, `the chips sit right under the bar (${geo.chips.top})`);
    assert.ok(geo.hero.top >= geo.chips.bottom - 1, `Batch B2: hero art (${geo.hero.top}) starts below chips (${geo.chips.bottom}) so chips never cover faces`);
    const img = await shot(b);
    // Inside the hero art below the chips, the bright yellow art is rendered cleanly.
    const [yr, yg] = img.at(200, Math.round(geo.hero.top + 80));
    assert.ok(yr > 200 && yg > 180, `the art itself, below the chips, is bright (${yr},${yg})`);
  } finally { await b.close(); }
});

test('content scrolls visibly under the bar, softly blurred and darkened (a pixel test), with no edge', { skip }, async () => {
  const b = await home(DARK, PHONE, true, true);
  try {
    await tall(b);
    // Put the second poster's top edge under the bar (its column has no heading text above it).
    const card = '#home-shelves .shelf:nth-of-type(2) .rail > :nth-child(2)';
    const to = await b.evaluate((c) => scrollY + document.querySelector(c).getBoundingClientRect().top - 26, card);
    await drive(b, to);
    await b.waitFor(() => document.querySelector('#appbar').classList.contains('is-scrolled'), { what: 'scrolled' });
    await settled(b);
    const x = await b.evaluate((c) => { const r = document.querySelector(c).getBoundingClientRect(); return Math.round(r.left + r.width / 2); }, card);
    const column = async () => { const img = await shot(b); const col = []; for (let y = 4; y < 40; y++) col.push(lum(img.at(x, y))); return col; }; // the rows around the poster's edge, inside the bar
    const steps = (col) => Math.max(...col.slice(1).map((v, i) => Math.abs(v - col[i])));
    const glass = await column();
    const seen = Math.max(...glass);
    assert.ok(seen > lum([30, 30, 34]), `the white poster shows through the bar, tinted (brightest ${seen.toFixed(3)})`);
    assert.ok(seen < lum([200, 200, 200]), 'darkened: not the poster at full strength');
    // The same page with the blur layer taken away: the poster's edge is then a sharp step; with it, a soft ramp.
    await b.evaluate(() => { const st = document.createElement('style'); st.id = 'no-blur'; st.textContent = '#appbar::before { display: none !important; }'; document.head.append(st); });
    await settled(b);
    const sharp = await column();
    assert.ok(steps(sharp) > 0.02, `without the blur the poster's edge is a hard step (${steps(sharp).toFixed(3)})`);
    assert.ok(steps(glass) < steps(sharp) * 0.5, `with it the edge is soft: a row-to-row step of ${steps(glass).toFixed(3)} against ${steps(sharp).toFixed(3)}`);
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('round 3: a row sliding under the top of the bar dissolves, never showing crisp half-pills above the wordmark', { skip }, async () => {
  const b = await home(DARK);
  try {
    await tall(b);
    const card = '#home-shelves .shelf:nth-of-type(2) .rail > :nth-child(2)'; // a white poster
    const to = await b.evaluate((c) => scrollY + document.querySelector(c).getBoundingClientRect().top + 60, card);
    await drive(b, to);
    await b.waitFor(() => document.querySelector('#appbar').classList.contains('is-scrolled'), { what: 'scrolled' });
    await settled(b);
    const x = await b.evaluate((c) => { const r = document.querySelector(c).getBoundingClientRect(); return Math.round(r.left + r.width / 2); }, card);
    const img = await shot(b);
    // The poster is white from the top of the screen down; the band must hide it where the status bar and the logo are.
    for (const y of [2, 10, 24, 40]) assert.ok(lum(img.at(x, y)) < lum([46, 46, 50]), `at y=${y} the white poster is hidden by the band (${img.at(x, y)})`);
    assert.ok(lum(img.at(x, 130)) > lum([200, 200, 200]), `below the bar the poster is itself (${img.at(x, 130)})`);
    // And it fades, it does not stop dead: the steps between rows down the band's foot are small.
    const col = []; for (let y = 36; y < 100; y++) col.push(lum(img.at(x, y)));
    const step = Math.max(...col.slice(1).map((v, i) => Math.abs(v - col[i])));
    assert.ok(step < 0.12, `the band's foot dissolves (largest row step ${step.toFixed(3)})`);
  } finally { await b.close(); }
});

test('the wordmark and icons stay readable (AA) over a white, a yellow and a dark hero, and over white posters when scrolled', { skip }, async () => {
  for (const [name, art, scrolled] of [['white hero', WHITE, 0], ['yellow hero', YELLOW, 0], ['dark hero', DARK, 0], ['white posters scrolled', DARK, 1]]) {
    const b = await home(art);
    try {
      if (scrolled) {
        await tall(b);
        const to = await b.evaluate(() => scrollY + document.querySelector('#home-shelves .shelf:nth-of-type(2) .card').getBoundingClientRect().top - 10);
        await drive(b, to);
        await b.waitFor(() => document.querySelector('#appbar').classList.contains('is-scrolled'), { what: 'scrolled' });
        await settled(b);
      }
      // The marks hidden (not removed): what is behind them is what a mark must stand against.
      await b.evaluate(() => { document.querySelector('.appbar-inner').style.visibility = 'hidden'; });
      const marks = await b.evaluate(() => {
        const box = (e) => { const r = e.getBoundingClientRect(); return { x0: Math.floor(r.left), x1: Math.ceil(r.right), y0: Math.floor(r.top), y1: Math.ceil(r.bottom) }; };
        const ink = getComputedStyle(document.querySelector('#i-wordmark path')).fill;
        return [{ what: 'wordmark', box: box(document.querySelector('.brand-wordmark')), colours: [ink] },
          ...[...document.querySelectorAll('#appbar .search .icon, #appbar .appbar-actions > a[href="#/downloads"] .icon')].filter((e) => e.getBoundingClientRect().width > 0).map((e) => ({ what: e.closest('.search') ? 'search icon' : 'downloads icon', box: box(e), colours: [getComputedStyle(e).color] }))];
      });
      assert.equal(marks.length, 3, 'wordmark, search icon, downloads icon');
      const img = await shot(b);
      for (const m of marks) {
        let worst = 0;
        for (let y = m.box.y0; y < m.box.y1; y++) for (let x = m.box.x0; x < m.box.x1; x++) worst = Math.max(worst, lum(img.at(x, y)));
        const weakest = m.colours.map(parse).reduce((a, c) => (lum(c) < lum(a) ? c : a));
        const bg = [0, 1, 2].map(() => Math.round(Math.pow(worst, 1 / 2.2) * 255));
        const contrast = (lum(weakest) + 0.05) / (worst + 0.05);
        assert.ok(contrast >= 4.5, `${name}: the ${m.what} against its brightest background pixel is ${contrast.toFixed(2)}:1 (needs 4.5; bg about ${bg[0]})`);
      }
      assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
    } finally { await b.close(); }
  }
});

test('the chips tuck away scrolling down and come back scrolling up or at the top; small jitters change nothing', { skip }, async () => {
  const b = await home();
  try {
    assert.equal(await compact(b), false);
    assert.deepEqual(await chipsState(b), { opacity: 1, visibility: 'visible' });
    await drive(b, 14, 2); // a nudge
    assert.equal(await compact(b), false, 'a nudge does not hide them');
    await drive(b, 120);
    await b.waitFor(() => document.body.classList.contains('bar-min'), { what: 'compact on the way down' });
    await settled(b);
    assert.deepEqual(await chipsState(b), { opacity: 0, visibility: 'hidden' });
    const barH = (await bar(b)).h;
    await drive(b, 110, 2); // a small wobble up does not bring them back
    assert.equal(await compact(b), true, 'a few pixels up keep them away');
    await drive(b, 60);
    await b.waitFor(() => !document.body.classList.contains('bar-min'), { what: 'back on the way up' });
    await settled(b);
    assert.deepEqual(await chipsState(b), { opacity: 1, visibility: 'visible' });
    await drive(b, 300);
    await b.waitFor(() => document.body.classList.contains('bar-min'), { what: 'away again' });
    await drive(b, 0, 60);
    await b.waitFor(() => !document.body.classList.contains('bar-min'), { what: 'back at the top' });
    await settled(b);
    assert.equal((await chipsState(b)).opacity, 1);
    assert.equal((await bar(b)).h, barH, 'the bar keeps its layout height (it tightens by transform only)');
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});

test('the bar compacts as the chips go: its glass and marks move up, and the wordmark eases down in size', { skip }, async () => {
  const b = await home();
  try {
    const at = () => b.evaluate(() => ({ tint: getComputedStyle(document.querySelector('#appbar'), '::after').transform, inner: getComputedStyle(document.querySelector('.appbar-inner')).transform,
      mark: getComputedStyle(document.querySelector('.brand-wordmark')).transform }));
    assert.deepEqual(await at(), { tint: 'none', inner: 'none', mark: 'none' });
    await drive(b, 200);
    await b.waitFor(() => document.body.classList.contains('bar-min'), { what: 'compact' });
    await settled(b);
    const c = await at();
    assert.equal(c.tint, 'matrix(1, 0, 0, 1, 0, -8)');
    assert.equal(c.inner, 'matrix(1, 0, 0, 1, 0, -4)');
    assert.match(c.mark, /matrix\(0\.9, 0, 0, 0\.9/);
  } finally { await b.close(); }
});

test('reduced motion: no animated collapse, the chips and the bar snap', { skip }, async () => {
  const b = await home();
  try {
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    const d = await b.evaluate(() => ['.home-chips', '.appbar-inner', '.brand-wordmark'].map((s) => getComputedStyle(document.querySelector(s)).transitionDuration)
      .concat(['::before', '::after'].map((p) => getComputedStyle(document.querySelector('#appbar'), p).transitionDuration)));
    for (const v of d) assert.ok(v.split(',').every((t) => parseFloat(t) < 0.001), `no animation (${v})`);
    await drive(b, 200);
    await b.waitFor(() => document.body.classList.contains('bar-min'), { what: 'compact' });
    // One frame later the chips are already gone: nothing is animating them.
    const running = await b.evaluate(() => document.getAnimations().filter((a) => a.playState === 'running' && a.effect?.target?.closest?.('.home-chips, #appbar, .appbar-inner')).length);
    assert.equal(running, 0);
    assert.deepEqual(await chipsState(b), { opacity: 0, visibility: 'hidden' });
    await b.send('Emulation.setEmulatedMedia', { features: [] });
    const d2 = await b.evaluate(() => getComputedStyle(document.querySelector('.home-chips')).transitionDuration);
    assert.match(d2, /0\.[0-9]+s/, 'it animates otherwise');
  } finally { await b.close(); }
});

test('no layout shift: nothing on the page moves when the chips or the bar change, or when Home loads', { skip }, async () => {
  const b = await home();
  try {
    const rects = () => b.evaluate(() => [...document.querySelectorAll('#home-hero, .hero-title, .hero-actions, #home-shelves .shelf-head, #home-shelves .rail .card')].slice(0, 12).map((e) => {
      const r = e.getBoundingClientRect(); return [r.x, r.y + scrollY, r.width, r.height].map((v) => Math.round(v * 10) / 10).join(',');
    }));
    const before = await rects();
    await drive(b, 200); await b.waitFor(() => document.body.classList.contains('bar-min'), { what: 'compact' }); await settled(b);
    assert.deepEqual(await rects(), before, 'compact: nothing moved');
    await drive(b, 0, 60); await b.waitFor(() => !document.body.classList.contains('bar-min'), { what: 'open' }); await settled(b);
    assert.deepEqual(await rects(), before, 'open again: nothing moved');
    // Batch B2: hero starts cleanly below the sticky chips strip and ends cleanly above the first row.
    const g = await b.evaluate(() => ({ chipsBottom: document.querySelector('.home-chips').getBoundingClientRect().bottom,
      heroTop: document.querySelector('#home-hero').getBoundingClientRect().top,
      heroBottom: document.querySelector('#home-hero').getBoundingClientRect().bottom,
      first: document.querySelector('#home-shelves .shelf-head').getBoundingClientRect().top }));
    assert.ok(g.heroTop >= g.chipsBottom - 1, `hero (${g.heroTop}) sits below chips (${g.chipsBottom})`);
    assert.ok(g.first > g.heroBottom);
  } finally { await b.close(); }
});

test('every tap target works: search, downloads, the account, and each chip; and the chips stay sticky under the bar', { skip }, async () => {
  const b = await home();
  try {
    const hit = (sel) => b.evaluate((s) => [...document.querySelectorAll(s)].map((e) => { const r = e.getBoundingClientRect(); const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return { ok: !!top && (top === e || e.contains(top)), w: Math.round(r.width), h: Math.round(r.height), what: s }; }), sel);
    const check = async (sels, minimum = 40) => { for (const sel of sels) { const rs = await hit(sel); assert.ok(rs.length > 0, sel); for (const r of rs) { assert.ok(r.ok, `${sel} is what a tap reaches`); if (!/brand/.test(sel)) assert.ok(r.w >= minimum && r.h >= minimum, `${sel} is ${r.w}x${r.h}`); } } };
    const bar = ['#appbar .brand', '#appbar .search', '#appbar .appbar-actions > a[href="#/downloads"]', '#appbar .avatar-btn'];
    assert.equal((await hit('.home-chips .chip')).length, 5);
    await check(bar);
    await check(['.home-chips .chip:nth-child(-n+4)']); // the fifth starts off screen; it scrolls in
    await drive(b, 200); await b.waitFor(() => document.body.classList.contains('bar-min'), { what: 'compact' }); await settled(b);
    await check(bar); // still where a thumb is, with the bar tightened
    await drive(b, 120); await b.waitFor(() => !document.body.classList.contains('bar-min'), { what: 'back' }); await settled(b);
    await check(bar);
    await check(['.home-chips .chip:nth-child(-n+4)']); // sticky: still under the bar, scrolled well down the page
    const stuck = await b.evaluate(() => ({ chips: document.querySelector('.home-chips').getBoundingClientRect().top, bar: document.querySelector('#appbar').getBoundingClientRect().bottom, y: scrollY }));
    assert.equal(stuck.chips, stuck.bar, `stuck right under the bar at scroll ${stuck.y}`);
    // A real tap on a chip goes to its page.
    await b.click('.home-chips .chip:nth-child(2)');
    await b.waitFor(() => location.hash.startsWith('#/movies?genre=Comedy'), { what: 'the Comedy page' });
  } finally { await b.close(); }
});

test('the glass respects the contrast the person asks for, and the status-bar inset needs no blur support', { skip }, async () => {
  const b = await home();
  try {
    // Less transparency (and more contrast): the solid, barely translucent bar, with its line.
    for (const feature of ['prefers-contrast', 'forced-colors']) {
      await b.send('Emulation.setEmulatedMedia', { features: [{ name: feature, value: feature === 'forced-colors' ? 'active' : 'more' }] });
      await settled(b); // the bar's colour is a 250 ms transition
      const s = await bar(b);
      assert.ok(Number(parse(s.bg.replace('rgba', 'rgb') + ' ')[0]) <= 12 || feature === 'forced-colors', `${feature}: ${s.bg}`);
      if (feature === 'prefers-contrast') {
        assert.equal(s.bg, 'rgba(10, 10, 12, 0.96)', 'the solid bar');
        for (const w of ['::before', '::after']) assert.equal((await layer(b, w)).display, 'none', `no ${w} layer`);
        assert.notEqual(s.border, 'rgba(0, 0, 0, 0)', 'its line is back');
      }
    }
    await b.send('Emulation.setEmulatedMedia', { features: [] });
    await settled(b);
    // The app shell (flag on) sets --app-safe-top; with no backdrop-filter in the browser the bar must still clear the status bar.
    const padded = await b.evaluate(() => {
      document.documentElement.style.setProperty('--app-safe-top', '47px');
      const s = getComputedStyle(document.querySelector('#appbar'));
      return { pad: s.paddingTop, h: s.height, chips: getComputedStyle(document.querySelector('.home-chips')).position, before: getComputedStyle(document.querySelector('#appbar'), '::before').backdropFilter };
    });
    assert.equal(padded.pad, '47px', 'the bar pads the status bar even without a blur');
    assert.equal(padded.h, '103px', '56 + the status bar');
    assert.equal(padded.before, 'none', 'and draws no blur here');
    assert.equal(padded.chips, 'sticky', 'the chips float under it');
  } finally { await b.close(); }
});

test('laptops, tablets and phone landscape keep the solid bar and the chips as they were', { skip }, async () => {
  for (const [name, viewport, mobile, chipsShown] of [['laptop', { width: 1440, height: 900 }, false, false], ['tablet', { width: 820, height: 1180 }, true, false], ['phone landscape', { width: 700, height: 360 }, true, true]]) {
    const b = await home(YELLOW, viewport, mobile);
    try {
      const s = await bar(b);
      assert.equal(s.bg, 'rgba(10, 10, 12, 0.96)', `${name}: the solid bar`);
      for (const w of ['::before', '::after']) { const l = await layer(b, w); assert.ok(l.content === 'none' || l.display === 'none', `${name}: no glass layer ${w} (${l.content}/${l.display})`); }
      const chips = await b.evaluate(() => ({ position: getComputedStyle(document.querySelector('.home-chips')).position, display: getComputedStyle(document.querySelector('.home-chips')).display }));
      assert.equal(chips.position, 'static', `${name}: the chips are in the flow`);
      assert.equal(chips.display !== 'none', chipsShown, `${name}: chips ${chips.display}`);
      const sticky = await b.evaluate(() => getComputedStyle(document.querySelector('#appbar')).position);
      assert.equal(sticky, 'fixed', `${name}: the bar is where it was`);
      await tall(b); await drive(b, 700); // the direction logic is off here: scrolling down never compacts anything
      assert.equal(await compact(b), false, `${name}: no compact state off a portrait phone`);
      assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
    } finally { await b.close(); }
  }
});

test('other pages get the glass bar too, with no layout change: Movies under the bar, and the empty-Home case', { skip }, async () => {
  const b = await launch({ answers: { ...answers(YELLOW), '/api/entertainment/recommendations': { hero: null, for_you: [10, 11, 12, 13].map((n) => film(n, null)), explore: [] } }, viewport: PHONE, mobile: true });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('#home-shelves .rail .card').length >= 4, { what: 'Home without a feature' });
    await settled(b);
    const g = await b.evaluate(() => ({ first: document.querySelector('#home-shelves .shelf-head, #continue-shelf .shelf-head').getBoundingClientRect().top, chipsBottom: document.querySelector('.home-chips').getBoundingClientRect().bottom, hero: getComputedStyle(document.querySelector('#home-hero')).display }));
    assert.ok(g.first >= g.chipsBottom, `the first row starts below the chips (${g.first} vs ${g.chipsBottom}) when there is no feature`);
    await b.evaluate(() => { location.hash = '#/movies'; });
    await b.waitFor(() => document.querySelector('#view-browse:not([hidden])'), { what: 'Movies' });
    const s = await bar(b);
    assert.equal(s.bg, 'rgba(0, 0, 0, 0)');
    assert.equal(s.h, 56);
    assert.deepEqual(await b.evaluate(() => window.__sbxErrors), []);
  } finally { await b.close(); }
});
