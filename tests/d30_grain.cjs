'use strict';
// Day 30 film grain (docs/UI.md "Day 30: film grain"). The owner: "push film grain overlay globally at least in beta",
// then picked "finer" on the beta. One static tile at 1 px specks, blended with overlay (black stays black), on by
// default, under every page, glow, bar, menu and sheet; never on the player; off for reduced transparency and more
// contrast (checked in headless Chrome too).
// Day 31 (the owner: "can we go finer film grain globally"): the tile drawn at 32px (half a CSS pixel a speck) on every
// layer, and the sign-in and set-up pages and the start-up splash, whose own grounds hid the page's grain, carry it too.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d30_grain.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { launch, chrome } = require('./sheet_browser.js');

const css = fs.readFileSync('app/static/styles.css', 'utf8');
const html = fs.readFileSync('app/static/index.html', 'utf8');
const start = css.indexOf('/* Day 30 film grain');
const grain = css.slice(start);
const rule = (selector) => {
  const m = new RegExp(`\\n\\s*${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`).exec(grain);
  return m ? m[1] : '';
};

test('on by default, from one versioned tile', () => {
  assert.ok(start > 0, 'the grain block');
  assert.match(html, /<html lang="en" class="grain">/);
  assert.match(rule('.grain'), /--grain:url\("\/static\/grain\.png"\);/);
  const png = fs.readFileSync('app/static/grain.png');
  assert.equal(png.subarray(1, 4).toString(), 'PNG');
  assert.ok(png.length <= 2048, `a small tile (${png.length} B)`);
  // Versioned and cached a year like every other shell URL: listed before styles.css, which names it.
  const assets = fs.readFileSync('app/assets.py', 'utf8');
  assert.ok(assets.indexOf('"grain.png"') > 0 && assets.indexOf('"grain.png"') < assets.indexOf('"styles.css"'));
});

test('under the words: page and title layers sit at z-index -1, never take a tap, never move', () => {
  const layer = rule('.grain body::before,\n.grain #title-content::after');
  assert.match(layer, /z-index:-1;/);
  assert.match(layer, /pointer-events:none;/);
  assert.match(layer, /background:var\(--grain\) 0 0 \/ var\(--grain-size\);/, 'one size for every layer (day 31)');
  assert.match(layer, /mix-blend-mode:overlay;/, 'finer: black stays black, the grain shows in mid-tones');
  assert.match(rule('.grain #title-content'), /background:var\(--bg-elevated\);/, 'the title\'s isolated group blends with the sheet\'s ground');
  assert.doesNotMatch(grain, /animation|transition/, 'static grain: no GPU or battery cost, nothing to fight the player');
  assert.match(rule('.grain .hero:not([class*="is-"])::before'), /z-index:-2;/, 'the hero glow under the grain');
  assert.match(grain, /\n\.grain #title-content::after \{\n\s+position:absolute;/, 'the title\'s grain over its glow, in the sheet');
});

test('never on the player; off for reduced transparency and more contrast', () => {
  // Named only to switch the grain off while it's open (the desk's review), never styled.
  assert.doesNotMatch(grain.replaceAll(':has(#player-dialog[open])', ''), /\.player|#player|video/,
    'the player is a dialog of its own: no grain over a moving picture');
  assert.match(grain, /@media \(prefers-reduced-transparency: reduce\), \(prefers-contrast: more\) \{\n\s+\.grain \{\n\s+--grain:none;/);
  const bars = /\.grain :is\(([^)]*)\) \{([^}]*)\}/.exec(grain);
  assert.ok(bars, 'the bars, menus and sheets');
  for (const name of ['.appbar', '.tabbar', '.menu', '.card-menu', '.modal']) assert.ok(bars[1].includes(name), name);
  assert.match(bars[2], /background-image:var\(--grain\);/, 'an image layer, under the element\'s own words');
  assert.match(bars[2], /background-blend-mode:overlay;/);
});

test('in the browser: on by default, overlay-blended; gone for reduced transparency and more contrast', { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
  const b = await launch({ answers: {} });
  try {
    await b.open('#/home');
    const grainOf = () => b.evaluate(() => {
      const s = getComputedStyle(document.body, '::before');
      return { image: s.backgroundImage, blend: s.mixBlendMode, bar: getComputedStyle(document.querySelector('.appbar')).backgroundImage };
    });
    const on = await grainOf();
    assert.match(on.image, /\/static\/grain\.png/);
    assert.equal(on.blend, 'overlay');
    assert.match(on.bar, /\/static\/grain\.png/);
    for (const feature of [{ name: 'prefers-reduced-transparency', value: 'reduce' }, { name: 'prefers-contrast', value: 'more' }]) {
      await b.send('Emulation.setEmulatedMedia', { features: [feature] });
      const off = await grainOf();
      assert.equal(off.image, 'none', `${feature.name}: ${feature.value}`);
      assert.equal(off.bar, 'none', `${feature.name}: ${feature.value} (the bars)`);
    }
    await b.send('Emulation.setEmulatedMedia', { features: [] });
    assert.match((await grainOf()).image, /\/static\/grain\.png/, 'back on with the defaults');
  } finally {
    await b.close();
  }
});

test('the desk\'s review: no grain layer lives under the open player; it is back when the player closes', { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
  const b = await launch({ answers: {} });
  try {
    await b.open('#/home');
    const layer = () => getComputedStyle(document.body, '::before').display;
    assert.equal(await b.evaluate(layer), 'block');
    // The player is a modal dialog of its own; open it as Play does (its contents don't matter here).
    await b.evaluate(() => document.querySelector('#player-dialog').showModal());
    assert.equal(await b.evaluate(layer), 'none', 'before: a full-screen layer under the film for the whole session');
    await b.evaluate(() => document.querySelector('#player-dialog').close());
    assert.equal(await b.evaluate(layer), 'block');
  } finally {
    await b.close();
  }
});

test('the desk\'s review: on a phone the hero has its own grain over its glow, so Home\'s arrival keeps the order', () => {
  const phone = css.slice(css.indexOf('@media (max-width: 767px) {\n  .grain .hero'));
  assert.match(phone, /\.grain \.hero:not\(\[class\*="is-"\]\)::after \{[^}]*z-index:-1;[^}]*background:var\(--grain\) 0 0 \/ var\(--grain-size\);[^}]*mix-blend-mode:overlay;/,
    'over the glow (z -2) in whatever stack the hero is in');
});

test('the desk\'s review: the grain lies over a page\'s colour spill (round 10\'s page background), black staying black', { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
  const b = await launch({ answers: {} });
  try {
    await b.open('#/watchlist');
    const page = () => {
      const s = getComputedStyle(document.querySelector('.view.page:not([hidden])'));
      return { top: s.backgroundImage.split(', radial')[0], blend: s.backgroundBlendMode, spill: /radial-gradient/.test(s.backgroundImage), ground: s.backgroundColor };
    };
    const on = await b.evaluate(page);
    assert.match(on.top, /\/static\/grain\.png/, 'before: the spill painted over the page\'s grain');
    assert.equal(on.blend, 'overlay, normal, normal');
    assert.equal(on.spill, true, 'the spill is still there, under it');
    assert.equal(on.ground, 'rgb(10, 10, 12)', 'the page\'s own ground, for overlay to keep black black');
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-contrast', value: 'more' }] });
    assert.equal((await b.evaluate(page)).top, 'none');
  } finally {
    await b.close();
  }
});

test('day 31, finer still: 32px a tile on a 2x screen and up, 64px below (the lead: 1x as before); every layer reads it', () => {
  assert.match(rule('.grain'), /--grain-size:32px;/);
  assert.match(grain, /@media \(max-resolution: 1\.5dppx\), \(-webkit-max-device-pixel-ratio: 1\.5\) \{\n\s+\.grain \{\n\s+--grain-size:64px;/,
    'a 1x screen keeps day 30\'s 64px: it can\'t draw a finer speck, and half-pixel specks only came out fainter');
  const block = grain.slice(0, grain.indexOf('/* ---------- ', 10) > 0 ? grain.indexOf('/* ---------- ', 10) : undefined);
  assert.doesNotMatch(block.replace(/--grain-size:(32|64)px;/g, '').replace(/\/\*[\s\S]*?\*\//g, ''), /\b(32|64)px/, 'no layer with a size of its own');
  assert.match(rule('.grain .view.page'), /var\(--grain\) 0 0 \/ var\(--grain-size\)/);
  // The sign-in / set-up pages and the start-up splash: the grain is their own top layer (none without html.grain).
  for (const sel of ['.auth-view', '.boot']) {
    const m = new RegExp(`\\n\\${sel} \\{([^}]*)\\}`).exec(css);
    assert.match(m?.[1] ?? '', /background:\s*var\(--grain, none\) 0 0 \/ var\(--grain-size, 32px\),[^;]*;\s*background-blend-mode:overlay, normal/, sel);
  }
  const bars = /\.grain :is\(([^)]*)\) \{([^}]*)\}/.exec(grain);
  assert.match(bars[2], /background-size:var\(--grain-size\);/);
});

test('day 31, in the browser: a 1x screen draws the tile at 64px as on day 30, a 2x screen at 32px', { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
  const b = await launch({ answers: {} });
  try {
    await b.open('#/home');
    const size = () => getComputedStyle(document.body, '::before').backgroundSize;
    for (const [scale, want] of [[1, '64px'], [2, '32px'], [3, '32px']]) {
      await b.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 800, deviceScaleFactor: scale, mobile: false });
      assert.equal(await b.waitFor((w, f) => (0, eval)(f)() === w && w, { what: `${want} at ${scale}x` }, want, `(${size})`), want, `${scale}x`);
    }
  } finally {
    await b.close();
  }
});

test('day 31, globally: the sign-in page carries the grain over its glows, black staying black; off for more contrast', { skip: !chrome() && 'no Chrome or Chromium' }, async () => {
  const b = await launch({ answers: { '/api/auth/session': { authenticated: false, setup_required: false } } });
  try {
    await b.send('Page.navigate', { url: 'http://clearstream.test/#/home' });
    const view = () => {
      const el = document.querySelector('#view-login:not([hidden])');
      if (!el) return null;
      const s = getComputedStyle(el);
      return { top: s.backgroundImage.split(', radial')[0], glows: (s.backgroundImage.match(/radial-gradient/g) || []).length,
        blend: s.backgroundBlendMode, ground: s.backgroundColor };
    };
    const on = await b.waitFor(view, { what: 'the sign-in page' });
    assert.match(on.top, /\/static\/grain\.png/, 'before: its own ground painted over the page\'s grain (none in either engine)');
    assert.equal(on.glows, 2, 'its two glows, under the grain');
    assert.equal(on.blend, 'overlay, normal, normal, normal', 'only the grain blends (the last layer is the ground)');
    assert.equal(on.ground, 'rgb(10, 10, 12)', 'its own ground, for overlay to keep black black');
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-contrast', value: 'more' }] });
    assert.equal((await b.evaluate(view)).top, 'none', 'the off switch holds here too');
  } finally {
    await b.close();
  }
});
