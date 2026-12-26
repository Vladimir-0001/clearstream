'use strict';
// Only a synthetic signed-out page. Empty fields exercise only local validation.
const test = require('node:test');
const assert = require('node:assert/strict');
const { chrome, launch, reply, ORIGIN } = require('./sheet_browser.js');

async function showForm(b, first) {
  await b.send('Page.navigate', { url: ORIGIN + '/#/home' });
  await b.waitFor(id => document.getElementById(id)?.offsetWidth > 0, {}, first);
  await b.send('Page.bringToFront');
  await b.waitFor(id => document.hasFocus() && document.activeElement?.id === id, {}, first);
  await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 1, y: 1 });
  await b.evaluate(() => document.fonts.ready.then(() => true));
}

// Another tab can take focus even between a successful Tab and the screenshot.
// Count blurs so a tab that came back during capture cannot hide the interruption.
async function pixelAbove(b, selector, distance, focused = selector) {
  for (let attempt = 0; attempt < 2; attempt++) {
    await b.send('Page.bringToFront');
    const sample = await b.waitFor((sel, expected) => {
      if (!document.hasFocus() || !document.activeElement.matches(expected + ':focus-visible')) return false;
      if (document.getAnimations().some(a => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity)) return false;
      if (window.__captureBlurs === undefined) {
        window.__captureBlurs = 0;
        window.addEventListener('blur', () => window.__captureBlurs++);
      }
      const r = document.querySelector(sel).getBoundingClientRect();
      return { x: Math.round(r.x + r.width / 2), y: Math.round(r.top), blurs: window.__captureBlurs };
    }, { what: 'keyboard focus on ' + focused }, selector, focused);
    const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
    const stable = await b.evaluate((expected, blurs) => document.hasFocus() && window.__captureBlurs === blurs &&
      document.activeElement.matches(expected + ':focus-visible'), focused, sample.blurs);
    if (stable) return readPixel(b, data, sample.x, sample.y - distance);
  }
  assert.fail('Lost foreground during both captures of ' + selector);
}

function readPixel(b, data, x, y) {
  return b.evaluate(async (png, x, y) => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + png;
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width = img.width; canvas.height = img.height;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(img, 0, 0);
    const pixel = ctx.getImageData(x, y, 1, 1).data;
    if (!pixel[3]) throw new Error('focus indicator outside the viewport');
    return [...pixel].slice(0, 3);
  }, data, x, y);
}

function luminance(rgb) {
  const [r, g, b] = rgb.map(c => c / 255).map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4);
  return .2126 * r + .7152 * g + .0722 * b;
}

for (const [width, height, count] of [[320, 568, 3], [390, 844, 3], [880, 720, 8], [1440, 900, 3], [1440, 900, 0]]) {
  test('Profiles at ' + width + ' with ' + count + ' names', { skip: !chrome() }, async () => {
    const accounts = Array.from({ length: count }, (_, n) => ({
      username: n ? 'FilmFan' + n : 'AnUnusuallyLongProfileName', avatar: '2:28',
    }));
    const b = await launch({ viewport: { width, height }, mobile: width < 768, answers: {
      '/api/auth/session': { authenticated: false, setup_required: false, accounts },
    } });
    try {
      await showForm(b, 'login-user');
      const r = await b.evaluate(() => {
        const q = s => document.querySelector(s), box = s => q(s).getBoundingClientRect();
        const tiles = [...document.querySelectorAll('#login-accounts button')];
        return {
          overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
          form: box('#login-form').width,
          headings: [getComputedStyle(q('#login-heading')),
            ...(tiles.length ? [getComputedStyle(q('#login-accounts'), '::before')] : [])]
            .map(css => [css.fontFamily.split(',')[0].replaceAll('"', ''), css.fontWeight]),
          layout: box('#login-accounts').right <= box('#login-user').left,
          tiles: tiles.map(el => {
            const face = el.querySelector('.av').getBoundingClientRect();
            return { side: face.width, height: face.height, y: face.top,
              unclipped: el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight };
          }),
        };
      });
      assert.equal(r.overflow, 0);
      assert.deepEqual(r.headings, count ? [['Inter', '700'], ['Inter', '700']] : [['Inter', '700']]);
      assert.equal(r.tiles.length, count);
      if (!count) assert.ok(r.form <= 400, 'no blank column for a new device');
      else {
        assert.equal(r.layout, width >= 880);
        assert.ok(r.tiles.every(t => t.side === t.height && t.side >= (width >= 880 ? 88 : 60) && t.unclipped), JSON.stringify(r.tiles));
        assert.equal(new Set(r.tiles.slice(0, 3).map(t => t.y)).size, 1);
        // A background tab can have an activeElement without :focus-visible. Programmatic
        // focus also inherits pointer modality. Traverse from the actual initial field instead.
        for (let i = count - 1; i >= 0; i--) {
          await b.key('Tab', { shift: true });
          const tileSelector = '#login-accounts button:nth-child(' + (i + 1) + ')';
          assert.deepEqual(await pixelAbove(b, tileSelector + ' .av', 5, tileSelector), [94, 234, 212]);
          const focus = await b.evaluate(index => {
            const tile = document.querySelectorAll('#login-accounts button')[index];
            const rect = tile.querySelector('.av').getBoundingClientRect();
            return document.activeElement === tile && !tile.matches(':hover') &&
              tile.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
          }, i);
          assert.ok(focus, 'keyboard focus at profile ' + i);
        }
      }
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('First use on a narrow phone has a single column and a reachable action', { skip: !chrome() }, async () => {
  const b = await launch({ viewport: { width: 320, height: 568 }, mobile: true, answers: {
    '/api/auth/session': { authenticated: false, setup_required: true, accounts: [] },
  } });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#setup-form')?.offsetWidth > 0);
    assert.ok(await b.evaluate(() => {
      const action = document.querySelector('#setup-form button[type=submit]');
      action.scrollIntoView({ block: 'center' });
      const r = action.getBoundingClientRect();
      return document.documentElement.scrollWidth === document.documentElement.clientWidth && r.height >= 44 &&
        action.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    }));
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

for (const [width, height] of [[320, 568], [390, 844], [1440, 900]]) {
  for (const page of ['picker', 'new device', 'first use']) {
    test('Invalid field focus at ' + width + ' on ' + page, { skip: !chrome() }, async t => {
      const setup = page === 'first use';
      const first = setup ? 'setup-token' : 'login-user';
      const accounts = page === 'picker' ? ['Alex', 'Sam', 'Jamie'].map(username => ({ username })) : [];
      const b = await launch({ viewport: { width, height }, mobile: width < 768, answers: {
        '/api/auth/session': { authenticated: false, setup_required: setup, accounts },
      } });
      try {
        await showForm(b, first);
        await b.key('Enter');
        const invalid = '#' + first + '[aria-invalid="true"]';
        await b.waitFor(sel => !!document.querySelector(sel), {}, invalid);
        await b.key('Tab');
        const resting = await pixelAbove(b, invalid, 3, setup ? '#setup-pass' : '#login-pass');
        await b.key('Tab', { shift: true });
        const ring = await pixelAbove(b, invalid, 3);
        const ratio = (luminance(ring) + .05) / (luminance(resting) + .05);
        t.diagnostic('focus contrast ' + ratio.toFixed(2) + ':1');
        assert.ok(ratio >= 3, JSON.stringify({ ring, resting, ratio }));
        assert.deepEqual(await b.errors(), []);
      } finally { await b.close(); }
    });
  }
}

test('The set-up link asks only for a password; an expired one says so and shows the token box', { skip: !chrome() }, async () => {
  const over = 'This set-up link has expired.';
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/auth/session': { authenticated: false, setup_required: true, accounts: [] },
    '/api/auth/setup': reply(403, { detail: over }),
  } });
  const shown = () => b.evaluate(() => ['setup-how', 'setup-token', 'setup-user', 'setup-pass'].filter(id => document.getElementById(id).offsetHeight > 0));
  try {
    await b.send('Page.navigate', { url: ORIGIN + '/#/setup?token=from-the-link' });
    await b.waitFor(() => document.activeElement?.id === 'setup-pass');
    assert.deepEqual(await shown(), ['setup-user', 'setup-pass']);
    assert.equal(await b.evaluate(() => location.hash), '');
    await b.evaluate(() => { for (const id of ['setup-pass', 'setup-pass2']) document.getElementById(id).value = 'a long enough password'; document.getElementById('setup-form').requestSubmit(); });
    await b.waitFor(words => document.getElementById('setup-error').textContent.includes(words), {}, over);
    assert.deepEqual(await shown(), ['setup-how', 'setup-token', 'setup-user', 'setup-pass']);
  } finally { await b.close(); }
});
