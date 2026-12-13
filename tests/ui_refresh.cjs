'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chromium';
const phone = { viewport: { width: 320, height: 640 }, mobile: true };
const film = (n) => ({
  id: 'tt' + (1000000 + n), kind: 'movie', title: 'Movie ' + n, year: '2025',
  genres: ['Adventure', 'Comedy'], poster: null, backdrop: null,
});
const answers = {
  '/api/entertainment/recommendations': {
    hero: film(0), for_you: Array.from({ length: 16 }, (_, i) => film(i + 1)), explore: [],
  },
};

test('subtitle choices fit inside the Settings panel on a small phone', { skip }, async () => {
  const b = await launch(phone);
  try {
    await b.open('#/settings');
    await b.waitFor(() => document.querySelector('.sub-look span'));
    await b.evaluate(() => document.fonts.ready.then(() => true));
    const result = await b.evaluate(() => {
      const panel = document.querySelector('.sub-look').closest('.panel').getBoundingClientRect();
      return [...document.querySelectorAll('.sub-look span')].filter((el) => {
        const box = el.getBoundingClientRect();
        return box.left < panel.left || box.right > panel.right || box.height < 44;
      }).map((el) => el.textContent);
    });
    assert.deepEqual(result, []);
    assert.equal(await b.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  } finally { await b.close(); }
});

test('Home keeps Play, My List and More info together at 320px', { skip }, async () => {
  const b = await launch({ ...phone, answers });
  try {
    await b.open();
    await b.waitFor(() => document.querySelector('.hero-info'));
    const bounds = await b.evaluate(async () => {
      await document.fonts.ready;
      return [...document.querySelectorAll('#home-hero .hero-actions button')]
        .map((el) => el.getBoundingClientRect()).filter((r) => r.width)
        .map((r) => ({ y: r.top, fits: r.left >= 0 && r.right <= innerWidth && r.height >= 44 }));
    });
    assert.equal(bounds.length, 3);
    assert.ok(bounds.every((r) => r.fits && r.y === bounds[0].y), JSON.stringify(bounds));
  } finally { await b.close(); }
});

test('shelf arrows are visible without hovering and scroll clear of the posters', { skip }, async () => {
  const b = await launch({ answers });
  try {
    await b.open();
    const selector = '#home-shelves .rail-nav.next:not([hidden])';
    await b.waitFor((sel) => document.querySelector(sel), {}, selector);
    await b.evaluate((sel) => document.querySelector(sel).scrollIntoView({ block: 'center' }), selector);
    const visible = await b.evaluate((sel) => {
      const button = document.querySelector(sel);
      const poster = button.closest('.shelf').querySelector('.poster');
      return getComputedStyle(button).opacity === '1' &&
        button.getBoundingClientRect().bottom <= poster.getBoundingClientRect().top;
    }, selector);
    assert.ok(visible);
    await b.click(selector);
    await b.waitFor(() => document.querySelector('#home-shelves .rail').scrollLeft > 0);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
