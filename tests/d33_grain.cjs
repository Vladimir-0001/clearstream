'use strict';
// Day 33 backdrop grain (docs/UI.md "Day 33: the texture goes quiet"). The owner: the film grain, one small 128 px tile
// over every page, "looks too cheap"; then, shown Spotify Wrapped's branding: "that's the kind of grain I want". So: fine
// (one device pixel), monochrome, organic, not repeating, on the dark ground and in the glows. Never a global overlay,
// never a blend mode, never on a poster, a word, the bars or the player; off for more contrast; no animation.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d33_grain.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const zlib = require('node:zlib');
const { launch, chrome } = require('./sheet_browser.js');

const css = fs.readFileSync('app/static/styles.css', 'utf8');
const html = fs.readFileSync('app/static/index.html', 'utf8');
const block = css.slice(css.indexOf('/* Day 33 backdrop grain'));

test('the day-30 overlay is gone: no class, no fixed layer, no blend, no old tile or dither', () => {
  assert.doesNotMatch(html, /class="grain"/);
  assert.doesNotMatch(css.replace(/\/\*[^]*?\*\//g, ''), /\.grain\b|background-blend-mode|dither/);
  assert.doesNotMatch(block.replace(/\/\*[^]*?\*\//g, ''), /blend-mode/, 'plain alpha, never blended');
  assert.equal(fs.existsSync('app/static/dither.png'), false);
  assert.equal(fs.existsSync('scripts/dither-tile.py'), false);
  assert.equal(fs.existsSync('tests/d30_grain.cjs'), false);
});

test('one 480 px versioned tile: a 2-bit palette of black and white alphas, never animated, never on the player', () => {
  const png = fs.readFileSync('app/static/grain.png');
  assert.equal(png.subarray(1, 4).toString(), 'PNG');
  assert.ok(png.length <= 64 * 1024, `a lean tile (${png.length} B)`);
  assert.equal(png.readUInt32BE(16), 480, 'a 480 px tile, 480 px wide');
  assert.equal(png.readUInt32BE(20), 480);
  assert.equal(png[24], 2, '2 bits');
  assert.equal(png[25], 3, 'a palette');
  const trns = png.indexOf('tRNS');
  assert.ok(trns > 0);
  const alphas = [...png.subarray(trns + 4, trns + 8)];
  assert.ok(Math.max(...alphas) <= 40, `soft: the strongest grain is black at ${Math.max(...alphas)}/255`);
  assert.ok(alphas.includes(0), 'a transparent state');
  // Not salt and pepper, not a pattern: neighbours correlate, but the tile has no period under 480.
  const idat = png.subarray(png.indexOf('IDAT') + 4, png.indexOf('IEND') - 8);
  const raw = zlib.inflateSync(idat);
  const row = (y) => raw.subarray(y * (1 + 120) + 1, (y + 1) * (1 + 120));
  let same = 0;
  for (let y = 0; y < 479; y += 1) if (row(y).equals(row(y + 1))) same += 1;
  assert.equal(same, 0, 'no two rows alike');
  for (const period of [64, 128, 240]) assert.ok(!row(0).equals(row(period)), `no ${period} px period`);
  const assets = fs.readFileSync('app/assets.py', 'utf8');
  assert.ok(assets.indexOf('"grain.png"') > 0 && assets.indexOf('"grain.png"') < assets.indexOf('"styles.css"'),
    'listed before styles.css, which names it: versioned and cached a year');
  assert.ok(block.length > 100, 'the Day 33 block');
  assert.doesNotMatch(block, /animation|transition|will-change|position:fixed|backdrop-filter/, 'static, no layer of its own');
  assert.doesNotMatch(block, /\.player|#player|video|:root::|html::/, 'nothing over the player or the whole page');
  assert.match(block, /@media \(prefers-contrast: more\) \{\s+:root \{\s+--grain:none;/);
  // One noise pixel is one device pixel: 480 css px at 1x, 320 at 1.5x, 240 at 2x, 160 at 3x.
  for (const [dppx, size] of [['1.25', 320], ['1.75', 240], ['2.75', 160]]) {
    assert.match(block, new RegExp(`min-resolution: ${dppx}dppx\\) \\{\\s+:root \\{\\s+--grain-size:${size}px;`));
  }
});

test('in the browser: the canvas and the grounds carry it, not the bars; off for more contrast; no console error', { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
  const b = await launch({ answers: {} });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.view.page'), { what: 'a page' });
    const look = () => b.evaluate(() => {
      const st = (el, pseudo) => (el ? getComputedStyle(el, pseudo) : {});
      return {
        root: getComputedStyle(document.documentElement).getPropertyValue('--grain').trim(),
        size: getComputedStyle(document.documentElement).getPropertyValue('--grain-size').trim(),
        body: st(document.body).backgroundImage,
        bodyBefore: st(document.body, '::before').content,
        blend: [document.body, document.querySelector('.view.page'), document.querySelector('.appbar')].map((e) => getComputedStyle(e).mixBlendMode),
        // Only the splash (.boot) is fixed and carries it, as its own gradient ground; never a layer over a page.
        fixedFull: [...document.querySelectorAll('body *')].filter((e) => {
          const s = getComputedStyle(e);
          return s.position === 'fixed' && /grain/.test(s.backgroundImage) && !e.classList.contains('boot');
        }).length,
        appbar: st(document.querySelector('.appbar')).backgroundImage,
        title: st(document.querySelector('.title-sheet')).backgroundImage,
        errors: window.__sbxErrors,
      };
    });
    const on = await look();
    assert.match(on.root, /\/static\/grain\.png/);
    assert.match(on.size, /^(480|320|240|160)px$/);
    assert.match(on.body, /grain\.png/, 'the canvas carries the grain');
    assert.match(on.title, /grain\.png/, 'a dialog paints over the canvas, so the title sheet carries it too');
    assert.ok(['none', 'normal', ''].includes(on.bodyBefore), 'no overlay on the body');
    assert.deepEqual(on.blend, ['normal', 'normal', 'normal']);
    assert.equal(on.fixedFull, 0, 'no fixed layer');
    assert.doesNotMatch(on.appbar, /grain/, 'not over the bar');
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-contrast', value: 'more' }] });
    const off = await look();
    assert.equal(off.root, 'none');
    assert.doesNotMatch(off.body, /grain\.png/);
    assert.doesNotMatch(off.title, /grain\.png/);
    await b.send('Emulation.setEmulatedMedia', { features: [] });
    assert.match((await look()).root, /grain\.png/, 'back on with the defaults');
    assert.deepEqual(on.errors, []);
    assert.deepEqual((await look()).errors, []);
  } finally {
    await b.close();
  }
});

// Day 37 (#550, docs/UI.md "Day 37: search owns the screen"): the one fixed layer with the grain is search's scrim on a
// phone, and only while the box has the focus (the page recedes under it, the title's glow still tints the ground);
// closed, it is no layer at all. Its base rule was fixed while hidden, which turned the "no fixed layer" check above red.
test('in the browser on a phone: search\'s scrim is the one fixed grain layer, only while search is open', { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
  const b = await launch({ answers: {}, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.view.page'), { what: 'a page' });
    const fixed = () => b.evaluate(() => [...document.querySelectorAll('body *')].filter((e) => {
      const s = getComputedStyle(e);
      return s.position === 'fixed' && /grain/.test(s.backgroundImage) && !e.classList.contains('boot');
    }).map((e) => `${e.className} ${getComputedStyle(e).display}`));
    assert.deepEqual(await fixed(), [], 'closed: no fixed layer');
    await b.evaluate(() => document.querySelector('#global-q').focus());
    await b.waitFor(() => getComputedStyle(document.querySelector('.search-scrim')).display === 'block', { what: 'the scrim, search open' });
    assert.deepEqual(await fixed(), ['search-scrim block'], 'open: the scrim alone');
    await b.evaluate(() => document.querySelector('#global-q').blur());
    await b.waitFor(() => getComputedStyle(document.querySelector('.search-scrim')).display === 'none', { what: 'the scrim gone' });
    assert.deepEqual(await fixed(), [], 'closed again: no fixed layer');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
